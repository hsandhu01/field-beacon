import argparse
import functools
import http.server
import json
import os
import secrets
import signal
import threading
import time
from pathlib import Path

from .collector import Collector, WEB_ROOT, make_server
from .core import stamp
from .demo import export, scenario
from .sensors import SensorError, read_sensor
from .spool import Spool
from .transport import flush, validate_url


def read_key(filename):
    value = Path(filename).read_text(encoding="ascii").strip()
    if len(value) != 64 or any(char not in "0123456789abcdefABCDEF" for char in value):
        raise ValueError("Key file must contain exactly 32 random bytes encoded as 64 hex characters.")
    return bytes.fromhex(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only Pi telemetry, durable buffering and authenticated delivery.")
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("keygen")
    keygen.add_argument("--output", default=".data/device.key")
    collector = commands.add_parser("collect")
    collector.add_argument("--device", default="pi-lab-01")
    collector.add_argument("--key-file", default=".data/device.key")
    collector.add_argument("--database", default=".data/collector.sqlite")
    collector.add_argument("--host", default="127.0.0.1")
    collector.add_argument("--port", type=int, default=4210)
    run = commands.add_parser("run")
    run.add_argument("--device", default="pi-lab-01")
    run.add_argument("--key-file", default=".data/device.key")
    run.add_argument("--database", default=".data/edge.sqlite")
    run.add_argument("--source", choices=["cpu", "ds18b20"], default="cpu")
    run.add_argument("--path")
    run.add_argument("--collector", default="http://127.0.0.1:4210")
    run.add_argument("--interval", type=float, default=5)
    run.add_argument("--allow-http", action="store_true")
    run.add_argument("--count", type=int, default=0, help="Stop after N attempts; zero runs until interrupted.")
    preview = commands.add_parser("preview")
    preview.add_argument("--port", type=int, default=4210)
    demo = commands.add_parser("demo")
    demo.add_argument("--scenario", choices=["normal", "heat", "outage", "sensor"], default="outage")
    generated = commands.add_parser("export-demo")
    generated.add_argument("--output", default="web/trace.json")
    args = parser.parse_args(argv)
    if args.command == "keygen":
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as file:
            file.write(secrets.token_hex(32) + "\n")
        print(json.dumps({"created": str(target), "secret_printed": False}))
    elif args.command == "demo":
        result = scenario(args.scenario)
        print(json.dumps({"scenario": args.scenario, "mode": result["mode"], **result["verification"]}, indent=2))
    elif args.command == "export-demo":
        print(json.dumps(export(args.output), indent=2))
    elif args.command in {"preview", "collect"}:
        hub = None
        if args.command == "collect":
            hub = Collector(args.database, {args.device: read_key(args.key_file)})
            server = make_server(hub, args.host, args.port)
        else:
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(WEB_ROOT))
            server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler)
        print(f"Field Beacon: http://127.0.0.1:{server.server_port}", flush=True)
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
        try:
            server.serve_forever(poll_interval=0.1)
        finally:
            server.server_close()
            if hub:
                hub.close()
    else:
        if not 1 <= args.interval <= 60 or args.count < 0:
            raise ValueError("Choose an interval from 1–60 seconds and a nonnegative attempt count.")
        if args.source == "ds18b20" and not args.path:
            raise ValueError("DS18B20 mode requires an explicit --path to its w1_slave file.")
        origin = validate_url(args.collector, args.allow_http)
        key = read_key(args.key_file)
        spool = Spool(args.database, args.device, args.source)
        stop = threading.Event()
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: stop.set())
        attempt = 0
        next_retry, backoff = 0, 1
        path = args.path or "/sys/class/thermal/thermal_zone0/temp"
        try:
            while not stop.is_set() and (args.count == 0 or attempt < args.count):
                started = time.monotonic()
                try:
                    temperature, error = read_sensor(args.source, path), None
                except SensorError as fault:
                    temperature, error = None, str(fault)
                captured = True
                try:
                    spool.capture(stamp(time.time()), temperature, error)
                except ValueError as fault:
                    if not str(fault).startswith("Outbox full"):
                        raise
                    captured = False
                delivery = "backoff"
                if time.monotonic() >= next_retry:
                    try:
                        result = flush(spool, origin, key, allow_http=args.allow_http)
                        delivery = "acknowledged" if result["sent"] else "empty"
                        next_retry, backoff = 0, 1
                    except (OSError, ValueError):
                        delivery = "retained_for_retry"
                        next_retry, backoff = time.monotonic() + backoff, min(60, backoff * 2)
                print(json.dumps({"captured": captured, "seq": spool.state()["seq"], "pending": spool.count(), "status": spool.state()["status"], "delivery": delivery}), flush=True)
                attempt += 1
                if not args.count or attempt < args.count:
                    stop.wait(max(0, args.interval - (time.monotonic() - started)))
        finally:
            spool.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit("field-beacon: " + str(error))
