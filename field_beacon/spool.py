"""Persistent edge state and a bounded, non-dropping transactional outbox."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .core import advance, canonical, initial_state, policy, validate_event


class Spool:
    def __init__(self, database, device, source, capacity=5000):
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, isolation_level=None)
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS outbox(seq INTEGER PRIMARY KEY,payload TEXT NOT NULL);")
        self.capacity = capacity
        binding = {"device": device, "source": source, "policy": policy(source)}
        validate_event({**binding, "seq": 1, "at": "2026-01-01T00:00:00Z", "temperature_c": None, "error": "read_error"})
        self.binding = binding
        with self.transaction():
            row = self.db.execute("SELECT value FROM meta WHERE key='binding'").fetchone()
            if row and json.loads(row[0]) != binding:
                raise ValueError("Spool belongs to another device, source or policy. Use a different database.")
            if not row:
                self.db.execute("INSERT INTO meta VALUES ('binding',?)", (canonical(binding).decode(),))
                self.db.execute("INSERT INTO meta VALUES ('state',?)", (canonical(initial_state()).decode(),))

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def state(self):
        return json.loads(self.db.execute("SELECT value FROM meta WHERE key='state'").fetchone()[0])

    def count(self):
        return self.db.execute("SELECT count(*) FROM outbox").fetchone()[0]

    def capture(self, at, temperature=None, error=None):
        with self.transaction():
            if self.count() >= self.capacity:
                raise ValueError("Outbox full: capture paused without discarding queued readings.")
            previous = self.state()
            event = {**self.binding, "seq": previous["seq"] + 1, "at": at, "temperature_c": temperature, "error": error}
            validate_event(event)
            state = advance(previous, event)
            self.db.execute("INSERT INTO outbox VALUES (?,?)", (event["seq"], canonical(event).decode()))
            self.db.execute("UPDATE meta SET value=? WHERE key='state'", (canonical(state).decode(),))
            return event

    def pending(self, limit=100):
        return [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM outbox ORDER BY seq LIMIT ?", (limit,))]

    def acknowledge(self, events, sequences):
        expected = [event["seq"] for event in events]
        if sequences != expected or any(type(seq) is not int for seq in sequences):
            raise ValueError("Collector acknowledgement did not match the submitted batch.")
        with self.transaction():
            for event in events:
                row = self.db.execute("SELECT payload FROM outbox WHERE seq=?", (event["seq"],)).fetchone()
                if row is None or row[0] != canonical(event).decode():
                    raise ValueError("Acknowledgement refers to a changed or missing outbox row.")
            self.db.executemany("DELETE FROM outbox WHERE seq=?", [(seq,) for seq in expected])

    def close(self):
        self.db.close()
