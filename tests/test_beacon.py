import hashlib
import hmac
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from field_beacon.collector import Collector, Rejected, make_server
from field_beacon.core import advance, canonical, initial_state, policy, stamp, utc, validate_event
from field_beacon.demo import scenario
from field_beacon.sensors import SensorError, parse_cpu, parse_ds18b20, read_sensor
from field_beacon.spool import Spool
from field_beacon.transport import flush, signature, validate_url

NOW = utc("2026-12-03T12:00:00Z")
KEY = b"test-device-key".ljust(32, b".")


def event(seq=1, temperature=22, error=None):
    return {"device": "pi-test", "seq": seq, "at": stamp(NOW), "source": "simulated", "temperature_c": temperature, "error": error, "policy": policy("simulated")}


class SensorTests(unittest.TestCase):
    def test_ds18b20_crc_and_signed_millidegrees(self):
        header = "9e 01 4b 46 7f ff 02 10 56 : crc=56 YES\n"
        self.assertEqual(parse_ds18b20(header + "9e 01 4b 46 7f ff 02 10 56 t=25875\n"), 25.875)
        self.assertEqual(parse_ds18b20(header + "00 00 t=-10250\n"), -10.25)
        with self.assertRaisesRegex(SensorError, "crc_failure"):
            parse_ds18b20(header.replace("YES", "NO") + "t=25000")

    def test_malformed_and_out_of_range_readings_do_not_become_zero(self):
        for text in ("", "YES\nt=20000", "00 00\nwat", "nan"):
            with self.assertRaises(SensorError):
                parse_ds18b20(text)
        for text in ("-1000", "nan", "200001", "123.5"):
            with self.assertRaises(SensorError):
                parse_cpu(text)
        self.assertEqual(parse_cpu("43500\n"), 43.5)

    def test_adapters_read_fixture_files_and_report_missing_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "temp"
            path.write_text("51000\n")
            self.assertEqual(read_sensor("cpu", path), 51)
            with self.assertRaisesRegex(SensorError, "missing_sensor"):
                read_sensor("cpu", Path(directory) / "missing")
            path.write_text("9e 01 4b 46 7f ff 02 10 56 : crc=56 YES\n9e t=22250\n")
            self.assertEqual(read_sensor("ds18b20", path), 22.25)


class PolicyTests(unittest.TestCase):
    def test_alarm_needs_consecutive_hot_samples_and_hysteresis_to_clear(self):
        state = initial_state()
        for seq, temperature in enumerate((31, 31, 29, 31, 31, 31, 29, 27, 27), 1):
            state = advance(state, event(seq, temperature))
            if seq < 6:
                self.assertFalse(state["alarm"])
            if 6 <= seq < 9:
                self.assertTrue(state["alarm"])
        self.assertFalse(state["alarm"])

    def test_sensor_fault_resets_confirmation_without_clearing_latched_alarm(self):
        state = initial_state()
        for seq in range(1, 4):
            state = advance(state, event(seq, 35))
        state = advance(state, event(4, None, "crc_failure"))
        self.assertEqual(state["status"], "sensor_fault")
        self.assertTrue(state["alarm"])
        self.assertEqual(state["last_valid_c"], 35)
        state = advance(state, event(5, 27))
        self.assertTrue(state["alarm"])
        self.assertFalse(advance(state, event(6, 27))["alarm"])

    def test_schema_rejects_nan_fabricated_fault_temperature_and_sequence_gaps(self):
        for patch_value in ({"temperature_c": float("nan")}, {"seq": True}, {"error": "missing_sensor"}, {"at": "2026-12-03Z"}, {"extra": "field"}):
            with self.assertRaises(ValueError):
                validate_event({**event(), **patch_value})
        with self.assertRaisesRegex(ValueError, "Non-contiguous"):
            advance(initial_state(), event(2))


class SpoolTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = str(Path(self.directory.name) / "edge.sqlite")
        self.spool = Spool(self.path, "pi-test", "simulated")

    def tearDown(self):
        self.spool.close()
        self.directory.cleanup()

    def test_queue_and_classifier_recover_after_restart(self):
        for seq in range(3):
            self.spool.capture(stamp(NOW + seq), 35)
        self.spool.close()
        self.spool = Spool(self.path, "pi-test", "simulated")
        self.assertEqual(self.spool.count(), 3)
        self.assertEqual(self.spool.state()["status"], "thermal_alarm")
        self.assertEqual(self.spool.capture(stamp(NOW + 4), 22)["seq"], 4)

    def test_capacity_pauses_capture_without_evicting_queued_data(self):
        self.spool.capacity = 2
        self.spool.capture(stamp(NOW), 22)
        self.spool.capture(stamp(NOW + 1), 22)
        with self.assertRaisesRegex(ValueError, "Outbox full"):
            self.spool.capture(stamp(NOW + 2), 22)
        self.assertEqual(self.spool.state()["seq"], 2)
        self.assertEqual(self.spool.count(), 2)

    def test_wrong_acknowledgement_does_not_delete_and_sequences_survive_ack(self):
        self.spool.capture(stamp(NOW), 22)
        pending = self.spool.pending()
        with self.assertRaises(ValueError):
            self.spool.acknowledge(pending, [2])
        self.assertEqual(self.spool.count(), 1)
        self.spool.acknowledge(pending, [1])
        self.assertEqual(self.spool.capture(stamp(NOW + 1), 22)["seq"], 2)

    def test_outbox_write_failure_rolls_back_sequence_and_classifier(self):
        self.spool.db.execute("CREATE TRIGGER reject_outbox BEFORE INSERT ON outbox BEGIN SELECT RAISE(ABORT, 'storage fault'); END")
        with self.assertRaises(sqlite3.Error):
            self.spool.capture(stamp(NOW), 35)
        self.assertEqual(self.spool.state(), initial_state())
        self.assertEqual(self.spool.count(), 0)

    def test_committed_capture_survives_abrupt_process_exit(self):
        child_path = str(Path(self.directory.name) / "child.sqlite")
        program = "from field_beacon.spool import Spool; import os,sys; s=Spool(sys.argv[1],'pi-test','simulated');s.capture('2026-12-03T12:00:00Z',22);os._exit(0)"
        subprocess.run([sys.executable, "-c", program, child_path], check=True)
        recovered = Spool(child_path, "pi-test", "simulated")
        try:
            self.assertEqual(recovered.count(), 1)
            self.assertEqual(recovered.state()["seq"], 1)
        finally:
            recovered.close()


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.clock = NOW
        self.collector = Collector(":memory:", {"pi-test": KEY}, clock=lambda: self.clock)

    def tearDown(self):
        self.collector.close()

    def send(self, rows, key=KEY, timestamp=None):
        timestamp = str(int(self.clock if timestamp is None else timestamp))
        body = canonical({"events": rows})
        return self.collector.receive("pi-test", timestamp, signature(key, "pi-test", timestamp, body), body)

    def test_signed_ingest_and_identical_retry_return_authenticated_receipts(self):
        body, signed = self.send([event()])
        self.assertEqual(signed, hmac.new(KEY, b"ack\n" + body, hashlib.sha256).hexdigest())
        response, _ = self.send([event()])
        self.assertEqual(json.loads(response)["duplicates"], 1)
        self.assertEqual(len(self.collector.snapshot()["devices"][0]["history"]), 1)

    def test_invalid_key_expired_request_and_tampered_body_are_rejected(self):
        with self.assertRaises(Rejected):
            self.send([event()], key=b"wrong-key-material-32-bytes-long")
        with self.assertRaises(Rejected):
            self.send([event()], timestamp=NOW - 301)
        body = canonical({"events": [event()]})
        with self.assertRaises(Rejected):
            self.collector.receive("pi-test", str(int(NOW)), signature(KEY, "pi-test", int(NOW), body), body + b" ")

    def test_gaps_conflicts_and_wrong_device_never_partially_commit_a_batch(self):
        self.send([event()])
        with self.assertRaises(Rejected):
            self.send([event(2), event(4)])
        self.assertEqual(self.collector.snapshot()["devices"][0]["state"]["seq"], 1)
        with self.assertRaises(Rejected):
            self.send([event(1, 99)])
        with self.assertRaises(Rejected):
            self.send([{**event(2), "device": "other"}])

    def test_collector_storage_failure_rolls_back_all_new_samples(self):
        self.collector.db.execute("CREATE TRIGGER fail_projection BEFORE INSERT ON devices BEGIN SELECT RAISE(ABORT, 'storage fault'); END")
        with self.assertRaises(sqlite3.Error):
            self.send([event()])
        self.assertEqual(self.collector.snapshot()["devices"], [])
        self.assertEqual(self.collector.db.execute("SELECT count(*) FROM samples").fetchone()[0], 0)

    def test_silence_and_clock_skew_are_visible_in_freshness(self):
        self.send([event()])
        self.clock += 16
        self.assertEqual(self.collector.snapshot()["devices"][0]["freshness"], "stale")
        self.send([{**event(2), "at": stamp(self.clock + 600)}])
        self.assertEqual(self.collector.snapshot()["devices"][0]["freshness"], "clock_skew")


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.edge = Spool(str(Path(self.directory.name) / "edge.sqlite"), "pi-test", "simulated")
        self.hub = Collector(str(Path(self.directory.name) / "hub.sqlite"), {"pi-test": KEY}, clock=lambda: NOW)
        self.server = make_server(self.hub)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.hub.close()
        self.edge.close()
        self.directory.cleanup()

    def test_lost_ack_retries_over_http_without_duplicate_storage(self):
        self.edge.capture(stamp(NOW), 35)
        with self.assertRaises(TimeoutError):
            flush(self.edge, self.origin, KEY, now=NOW, lose_ack=True)
        self.assertEqual(self.edge.count(), 1)
        self.assertEqual(self.hub.snapshot()["devices"][0]["state"]["seq"], 1)
        response = flush(self.edge, self.origin, KEY, now=NOW)
        self.assertEqual(response["duplicates"], 1)
        self.assertEqual(self.edge.count(), 0)
        self.assertEqual(self.hub.snapshot()["devices"][0]["state"], self.edge.state())

    def test_network_failure_preserves_pending_samples(self):
        self.edge.capture(stamp(NOW), 22)
        with self.assertRaises(OSError):
            flush(self.edge, "http://127.0.0.1:1", KEY, now=NOW)
        self.assertEqual(self.edge.count(), 1)

    def test_collector_restart_preserves_the_lost_ack_receipt(self):
        self.edge.capture(stamp(NOW), 22)
        with self.assertRaises(TimeoutError):
            flush(self.edge, self.origin, KEY, now=NOW, lose_ack=True)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.hub.close()
        self.hub = Collector(str(Path(self.directory.name) / "hub.sqlite"), {"pi-test": KEY}, clock=lambda: NOW)
        self.server = make_server(self.hub)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(flush(self.edge, self.origin, KEY, now=NOW)["duplicates"], 1)
        self.assertEqual(self.edge.count(), 0)

    def test_cpu_fixture_reaches_the_collector_through_the_real_device_cli(self):
        self.hub.clock = time.time
        path = Path(self.directory.name) / "cpu-temp"
        path.write_text("43500\n")
        keyfile = Path(self.directory.name) / "device.key"
        keyfile.write_text(KEY.hex())
        completed = subprocess.run([sys.executable, "-m", "field_beacon", "run", "--device", "pi-test", "--source", "cpu", "--path", str(path), "--key-file", str(keyfile), "--database", str(Path(self.directory.name) / "cpu-edge.sqlite"), "--collector", self.origin, "--count", "1"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(completed.stdout)["pending"], 0)
        device = self.hub.snapshot()["devices"][0]
        self.assertEqual(device["source"], "cpu")
        self.assertEqual(device["history"][-1]["temperature_c"], 43.5)

    def test_unsigned_ack_cannot_delete_samples(self):
        self.edge.capture(stamp(NOW), 22)
        class Response:
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *_): return None
            def read(self, _): return b'{"device":"pi-test","accepted":[1]}'
        with patch("urllib.request.OpenerDirector.open", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "signature"):
                flush(self.edge, self.origin, KEY, now=NOW)
        self.assertEqual(self.edge.count(), 1)

    def test_read_only_snapshot_and_private_paths(self):
        flush(self.edge, self.origin, KEY, now=NOW)
        with urllib.request.urlopen(self.origin + "/health") as response:
            self.assertEqual(json.load(response)["status"], "ok")
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.origin + "/field_beacon/collector.py")


class DemoTests(unittest.TestCase):
    def test_outage_scenario_proves_complete_delivery_and_state_equivalence(self):
        result = scenario("outage")
        self.assertTrue(result["verification"]["passed"])
        self.assertEqual(result["verification"]["stored_unique"], 30)
        self.assertEqual(result["verification"]["duplicate_receipts"], 11)
        self.assertTrue(any(frame["pending"] > 0 for frame in result["frames"]))
        self.assertTrue(any(frame["hub"]["devices"][0]["freshness"] == "stale" for frame in result["frames"] if frame["hub"]["devices"]))

    def test_url_policy_rejects_credentialed_or_unapproved_cleartext_endpoints(self):
        for url in ("ftp://example.com", "http://user:secret@example.com", "http://example.com", "https://example.com/secret-path", "https://example.com?key=x"):
            with self.assertRaises(ValueError):
                validate_url(url)
        self.assertEqual(validate_url("http://192.0.2.1", allow_http=True), "http://192.0.2.1")


if __name__ == "__main__":
    unittest.main()
