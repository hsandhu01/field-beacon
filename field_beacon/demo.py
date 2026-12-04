"""Generate recorded, explicitly simulated evidence through the real HTTP pipeline."""
import json
import hashlib
import secrets
import tempfile
import threading
from pathlib import Path

from .collector import Collector, make_server
from .core import stamp, utc
from .spool import Spool
from .transport import flush


def scenario(name):
    with tempfile.TemporaryDirectory(prefix="field-beacon-") as directory:
        key = secrets.token_bytes(32)
        clock = {"now": utc("2026-12-03T12:00:00Z")}
        hub = Collector(str(Path(directory) / "hub.sqlite"), {"pi-lab-01": key}, clock=lambda: clock["now"])
        server = make_server(hub)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        edge = Spool(str(Path(directory) / "edge.sqlite"), "pi-lab-01", "simulated")
        frames = []
        try:
            total = 30 if name == "outage" else 24
            for index in range(total):
                clock["now"] = utc("2026-12-03T12:00:00Z") + index * 5
                temperature = round(22 + (index % 7) * 0.13, 2)
                if name in {"heat", "outage"} and 6 <= index <= 13:
                    temperature = 34 + (index % 3) * 0.2
                elif name in {"heat", "outage"} and 14 <= index <= 16:
                    temperature = 29
                missing = name == "sensor" and 8 <= index <= 12
                offline = name == "outage" and 8 <= index <= 17
                event = edge.capture(stamp(clock["now"]), None if missing else temperature, "missing_sensor" if missing else None)
                delivery = "paused" if offline else "delivered"
                lost = name == "outage" and index == 18
                if not offline:
                    try:
                        flush(edge, f"http://127.0.0.1:{server.server_port}", key, now=clock["now"], lose_ack=lost)
                    except TimeoutError:
                        delivery = "acknowledgement_lost"
                frames.append({"tick": index, "at": event["at"], "delivery": delivery, "pending": edge.count(), "edge": {**edge.state(), "temperature_c": event["temperature_c"], "error": event["error"]}, "hub": hub.snapshot()})
            final = hub.snapshot()
            count = hub.db.execute("SELECT count(*) FROM samples").fetchone()[0]
            if count != total or edge.count() != 0 or final["devices"][0]["state"] != edge.state():
                raise AssertionError("Demo failed to deliver or reconstruct every simulated sample.")
            if name == "outage" and final["duplicates"] != 11:
                raise AssertionError("Lost-ack retry did not deduplicate its expected batch.")
            return {"name": name, "mode": "recorded_simulation", "hardware_verified": False, "frames": frames, "verification": {"passed": True, "captured": total, "stored_unique": count, "pending": edge.count(), "duplicate_receipts": final["duplicates"], "states_match": True}}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            hub.close()
            edge.close()


def export(output):
    result = {"schemaVersion": 1, "mode": "recorded_simulation", "scenarios": {name: scenario(name) for name in ("normal", "heat", "outage", "sensor")}}
    source = Path(__file__).parent
    fingerprint = hashlib.sha256()
    files = sorted(source.glob("*.py"))
    for file in files:
        fingerprint.update(("field_beacon/" + file.name + "\n").encode())
        fingerprint.update(file.read_bytes())
        fingerprint.update(b"\n")
    result["source"] = {"files": ["field_beacon/" + file.name for file in files], "sha256": fingerprint.hexdigest()}
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(json.dumps(result, separators=(",", ":")) + "\n", encoding="utf-8")
    return {"passed": True, "output": str(output), "scenarios": {name: value["verification"] for name, value in result["scenarios"].items()}}
