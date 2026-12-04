# Field Beacon

**A resilient edge telemetry system for Linux-based Raspberry Pi devices.** Read a temperature source, persist evidence locally, deliver authenticated batches, recover after outages, and distinguish stale data from healthy observations.

An independent hardware and systems engineering project by Harry Sandhu.

![Field Beacon recorded telemetry console](docs/desktop.png)

## Try it without hardware

Requires **Python 3.10+** with its standard-library SQLite module. No package installation, accounts or external services.

```sh
git clone https://github.com/hsandhu01/field-beacon.git
cd field-beacon
python3 -m field_beacon demo
python3 -m field_beacon preview
```

Open **http://127.0.0.1:4210**. The included dashboard replay is explicitly labeled **Recorded simulation**. Switch among normal operation, thermal alarm/recovery, delivery outage/lost acknowledgement and sensor disconnection; scrub the timeline or play it back.

The demo command exercises a real Python spool and HTTP collector in isolated temporary storage. Its simulated outage pauses delivery, then deliberately loses one response *after* the collector commits. The sender retries, the collector recognizes matching duplicates, and the outbox drains only after authentic acknowledgement. A separate test exercises an actual connection failure.

**No physical Raspberry Pi or sensor was connected during verification.** Real adapters are implemented and tested against file fixtures. The public hosted site cannot reach a private Pi and replays recorded data; your locally running collector serves its own data using the same dashboard.

## Connect a Raspberry Pi

On a Linux-based Pi with Python 3.10+, the simplest first source is the board’s CPU thermal sysfs file. It requires no additional wiring:

```sh
# Run from this checkout on your Pi:
python3 -m field_beacon keygen
python3 -m field_beacon collect

# In a second terminal, from the same checkout:
python3 -m field_beacon run --source cpu
```

Open the local collector dashboard at port 4210. It switches to **Collector data** after detecting the same-origin API. The key generator writes a new 32-byte random key as hex to ignored `.data/device.key`, using owner-only permissions and refusing to overwrite an existing key. It does not print the secret.

The default CPU path is `/sys/class/thermal/thermal_zone0/temp`; confirm the corresponding `type` on your OS, or choose another path with `--path`. CPU temperature is **not ambient room temperature**. The optional DS18B20 adapter reads a configured Linux 1-Wire `w1_slave` file and requires a valid driver CRC result. See [the Raspberry Pi setup guide](docs/raspberry-pi.md) for source selection, optional probe setup, remote viewing and the systemd template.

## What is implemented

| Capability | Concrete behavior |
| --- | --- |
| Hardware boundary | Read-only CPU thermal and DS18B20 Linux file adapters. Missing, malformed, CRC-failed and out-of-range readings become fault samples with no fabricated temperature. |
| Offline evidence | SQLite WAL / FULL transactions commit a monotonic device sequence, classifier state and outbox row together before network delivery. |
| Backpressure | A 5,000-row outbox refuses further capture when full instead of silently evicting unconfirmed records. Delivery attempts continue so capture can resume. |
| Authenticated requests | HMAC-SHA256 covers request timestamp, device ID and exact batch bytes. Requests outside a five-minute authentication window fail. |
| Authenticated receipts | Acknowledgements are signed and bound to the exact request-body digest. The edge verifies them before deleting matching outbox rows. |
| Ordered deduplication | Collector sequence keys accept matching retries without duplicate storage, reject conflicting payloads and prevent a new sequence from skipping earlier data. |
| Alarm hysteresis | Three consecutive high samples trip; two consecutive below-clear samples clear. Faults reset counters without clearing a latched alarm. |
| Freshness | The collector exposes both observation and receipt age. Silent/old data becomes stale; sufficiently future-dated observations produce a clock-skew state. |
| Deployment shape | Separate device/collector databases, loopback-first HTTP service, bounded batches, retry backoff, device CLI, and an inspectable systemd template. |

This is read-only telemetry. It does not control GPIO outputs, fans, relays or equipment and is not a safety controller, calibrated instrument or medical/food-storage alarm system.

## Verification evidence

**24 automated tests** cover sensor parsing and file fixtures, consecutive-sample policy, NaN/invalid input, non-dropping capacity limits, invalid acknowledgements, injected database failures, sequence persistence after abrupt process exit, collector restart, request tampering/expiry, conflict/gap rejection, freshness, network failure and the real device CLI with a CPU-file fixture.

Four recorded scenarios pass final delivery and edge/collector state-equivalence checks:

| Scenario | Captured | Stored uniquely | Matching duplicates | Final pending |
| --- | --- | --- | --- | --- |
| Normal | 24 | 24 | 0 | 0 |
| Thermal alarm/recovery | 24 | 24 | 0 | 0 |
| Outage and lost acknowledgement | 30 | 30 | 11 | 0 |
| Sensor fault/recovery | 24 | 24 | 0 | 0 |

The replay file includes a fingerprint of the Python source used to generate it. The dashboard distinguishes whole-scenario evidence from the current replay position. Lost acknowledgement and paused delivery are intentional fault injections, not claims about measured radio-network behavior.

Chrome checks verify replay controls, retry evidence, missing-reading gaps, playback, the hardware guide and a 390px layout. They also start an isolated collector, route a CPU-file fixture through the actual adapter/spool/HTTP path, verify its dashboard mode, then stop it and confirm the page shows disconnection rather than frozen healthy data.

```sh
python3 -m unittest discover -s tests -v
python3 -m field_beacon export-demo
python3 scripts/build.py
```

CI repeats tests, scenario generation and the static build on Python 3.10, 3.12 and 3.13. Optional Chrome checks use Node 22+ as a development helper:

```sh
# Start the preview separately. With Chrome installed:
google-chrome --headless --no-sandbox --remote-debugging-port=9555 --user-data-dir=/tmp/field-beacon-chrome about:blank
node scripts/browser-check.mjs
```

## Policy and protocol

Simulated/probe sources default to a 30°C trip threshold and clear below 28°C. CPU defaults are 80°C / 75°C. These are example application thresholds, **not manufacturer operating limits**. A stream’s source and policy remain fixed; use a new device identity and separate databases when changing them. Outbox state remains durable after successful delivery so sequence numbers never restart at one just because the queue is empty.

The sender attempts batches of up to 100 records with a five-second request timeout and exponential retry delays capped at 60 seconds. Collection and sending share a loop; this is best-effort sampling, not a hard real-time scheduler. A blocked kernel sensor read is not supervised by a hardware watchdog. Collector freshness is a receiver-side age check, not proof that the device process is alive.

The collector uses one SQLite connection behind a lock and atomic per-batch transactions. Its prototype retention limit is 50,000 samples per device; reaching it rejects new ingestion rather than deleting deduplication history. The dashboard shows the last 120 accepted samples. Production retention, storage quotas and a safe compaction protocol remain future work.

HMAC authenticates data but does not encrypt it. Non-loopback plain HTTP requires an explicit `--allow-http` for a trusted lab network; use HTTPS with an appropriate reverse proxy outside that setting. Signed error responses are not needed for deletion because only verified successful receipts can clear the outbox. HTTP redirects are refused. The receiver’s read-only dashboard API is unauthenticated and loopback-bound by default; do not expose it publicly without an access-control layer.

See [architecture and failure semantics](docs/architecture.md) and [the demonstration walkthrough](docs/demo-walkthrough.md).

## Limits

Physical board compatibility, wiring, sensor calibration, SD-card power-loss behavior, long-duration operation, WAN performance and production security deployment are **unverified**. File fixtures validate software contracts, not electrical behavior. No cloud-managed fleet, MQTT broker, remote actuation, provisioning service, hardware watchdog, key rotation, OTA update system or fleet-scale performance claim is included.

SQLite FULL durability depends on the filesystem/device honoring synchronization. Device keys and local databases are not encrypted. Losing an edge database while reusing its old identity requires explicit recovery/re-enrollment; the collector will reject a restarted sequence rather than silently hide missing evidence.

MIT licensed. See [LICENSE](LICENSE).
