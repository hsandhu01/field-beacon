"""Loopback-first telemetry receiver and read-only operator dashboard."""
import hashlib
import hmac
import json
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, unquote

from .core import advance, canonical, digest, initial_state, stamp, utc, validate_event
from .transport import signature

WEB_ROOT = Path(__file__).resolve().parent.parent / "web"


class Rejected(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Collector:
    def __init__(self, database, keys, clock=time.time):
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        if not keys or len(keys) > 64 or any(not isinstance(value, bytes) or len(value) < 32 for value in keys.values()):
            raise ValueError("Configure 1–64 device keys with at least 32 bytes each.")
        self.keys, self.clock, self.lock = keys, clock, threading.RLock()
        self.db = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
          CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, source TEXT NOT NULL, policy TEXT NOT NULL, state TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS samples(device TEXT NOT NULL,seq INTEGER NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL,
            state TEXT NOT NULL,received_at TEXT NOT NULL,changed INTEGER NOT NULL,PRIMARY KEY(device,seq));
          CREATE TABLE IF NOT EXISTS counters(key TEXT PRIMARY KEY,value INTEGER NOT NULL);
          INSERT OR IGNORE INTO counters VALUES ('duplicates',0);""")

    def receive(self, device, timestamp, signed, body):
        key = self.keys.get(device)
        if key is None or not isinstance(timestamp, str) or not timestamp.isdigit() or len(timestamp) > 12:
            raise Rejected(401, "Valid device authentication required.")
        if not isinstance(signed, str) or not re.fullmatch(r"[0-9a-f]{64}", signed) or abs(self.clock() - int(timestamp)) > 300 or not hmac.compare_digest(signature(key, device, timestamp, body), signed):
            raise Rejected(401, "Signature invalid or request timestamp expired.")
        if len(body) > 65536:
            raise Rejected(413, "Telemetry body exceeds 64 KiB.")
        try:
            data = json.loads(body)
            if not isinstance(data, dict) or set(data) != {"events"} or not isinstance(data["events"], list) or not 1 <= len(data["events"]) <= 100:
                raise ValueError("Submit 1–100 telemetry events.")
            events = [validate_event(event) for event in data["events"]]
            if any(event["device"] != device for event in events) or any(a["seq"] >= b["seq"] for a, b in zip(events, events[1:])):
                raise ValueError("Events must match the authenticated device in increasing sequence order.")
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise Rejected(400, str(error)) from None
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute("SELECT * FROM devices WHERE id=?", (device,)).fetchone()
                state = json.loads(row["state"]) if row else initial_state()
                source = row["source"] if row else events[0]["source"]
                rules = row["policy"] if row else canonical(events[0]["policy"]).decode()
                duplicate_count = 0
                for event in events:
                    content_hash = digest(event)
                    old = self.db.execute("SELECT digest FROM samples WHERE device=? AND seq=?", (device, event["seq"])).fetchone()
                    if old:
                        if old["digest"] != content_hash:
                            raise Rejected(409, "Sequence already contains a different payload.")
                        duplicate_count += 1
                        continue
                    if event["source"] != source or canonical(event["policy"]).decode() != rules:
                        raise Rejected(409, "Source or policy changed within a device stream.")
                    if event["seq"] != state["seq"] + 1:
                        raise Rejected(409, "Missing earlier sequence; replay the ordered outbox first.")
                    next_state = advance(state, event)
                    self.db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?)", (device, event["seq"], canonical(event).decode(), content_hash, canonical(next_state).decode(), stamp(self.clock()), int(next_state["status"] != state["status"])))
                    state = next_state
                if state["seq"] > 50000:
                    raise Rejected(503, "Prototype per-device retention limit reached.")
                self.db.execute("INSERT OR REPLACE INTO devices VALUES (?,?,?,?)", (device, source, rules, canonical(state).decode()))
                self.db.execute("UPDATE counters SET value=value+? WHERE key='duplicates'", (duplicate_count,))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        result = {"device": device, "accepted": [event["seq"] for event in events], "duplicates": duplicate_count, "batch_digest": hashlib.sha256(body).hexdigest()}
        encoded = canonical(result)
        return encoded, hmac.new(key, b"ack\n" + encoded, hashlib.sha256).hexdigest()

    def snapshot(self):
        with self.lock:
            devices = []
            for row in self.db.execute("SELECT * FROM devices ORDER BY id"):
                state = json.loads(row["state"])
                samples = self.db.execute("SELECT payload,state,received_at,changed FROM samples WHERE device=? ORDER BY seq DESC LIMIT 120", (row["id"],)).fetchall()
                history = [{**json.loads(item["payload"]), "state": json.loads(item["state"]), "received_at": item["received_at"], "changed": bool(item["changed"])} for item in reversed(samples)]
                last = history[-1]
                observed_age = self.clock() - utc(last["at"])
                received_age = self.clock() - utc(last["received_at"])
                freshness = "clock_skew" if observed_age < -300 else "stale" if max(observed_age, received_age) > 15 else "fresh"
                devices.append({"id": row["id"], "source": row["source"], "policy": json.loads(row["policy"]), "state": state, "history": history, "freshness": freshness, "observed_age_s": round(observed_age, 1), "received_age_s": round(received_age, 1)})
            return {"mode": "collector", "at": stamp(self.clock()), "devices": devices, "duplicates": self.db.execute("SELECT value FROM counters WHERE key='duplicates'").fetchone()[0]}

    def close(self):
        self.db.close()


def make_server(collector, host="127.0.0.1", port=0, web_root=WEB_ROOT):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *_):
            pass

        def reply(self, status, content, content_type="application/json", headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            try:
                if self.path != "/api/ingest":
                    raise Rejected(404, "Unknown route.")
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    raise Rejected(415, "Use application/json.")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise Rejected(413, "Body must be 1–65536 bytes.")
                body = self.rfile.read(length)
                if len(body) != length:
                    raise Rejected(400, "Incomplete request body.")
                content, signed = collector.receive(self.headers.get("X-Beacon-Device", ""), self.headers.get("X-Beacon-Time", ""), self.headers.get("X-Beacon-Signature", ""), body)
                self.reply(200, content, headers={"X-Beacon-Ack": signed})
            except Rejected as error:
                self.reply(error.status, canonical({"error": str(error)}))
            except (ValueError, TypeError):
                self.reply(400, canonical({"error": "Invalid request."}))
            except (OSError, sqlite3.Error):
                self.reply(503, canonical({"error": "Collector unavailable; retain the outbox."}))

        def do_GET(self):
            route = urlsplit(self.path).path
            if route == "/api/snapshot":
                self.reply(200, canonical(collector.snapshot()))
                return
            if route == "/health":
                self.reply(200, canonical({"status": "ok"}))
                return
            try:
                relative = unquote(route).lstrip("/") or "index.html"
                target = (web_root / relative).resolve()
                if web_root.resolve() not in target.parents or not target.is_file():
                    raise FileNotFoundError()
                mime = {".html": "text/html; charset=utf-8", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml"}.get(target.suffix, "application/octet-stream")
                self.reply(200, target.read_bytes(), mime)
            except (OSError, ValueError):
                self.reply(404, canonical({"error": "Not found."}))
    class Server(ThreadingHTTPServer):
        daemon_threads = False
    return Server((host, port), Handler)
