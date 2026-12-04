"""Isolated browser-QA collector with a fake CPU sysfs file, never a hardware claim."""
import json
import secrets
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from field_beacon.collector import Collector, make_server
from field_beacon.core import stamp
from field_beacon.sensors import read_sensor
from field_beacon.spool import Spool
from field_beacon.transport import flush

with tempfile.TemporaryDirectory(prefix="beacon-browser-fixture-") as directory:
    root = Path(directory)
    key = secrets.token_bytes(32)
    cpu = root / "fake-cpu-temp"
    cpu.write_text("43500\n")
    hub = Collector(str(root / "hub.sqlite"), {"fixture-pi": key})
    server = make_server(hub)
    edge = Spool(str(root / "edge.sqlite"), "fixture-pi", "cpu")
    edge.capture(stamp(time.time()), read_sensor("cpu", cpu))
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
    thread.start()
    flush(edge, f"http://127.0.0.1:{server.server_port}", key)
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    print(json.dumps({"port": server.server_port}), flush=True)
    try:
        stop.wait()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=6)
        edge.close()
        hub.close()
