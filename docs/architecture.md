# Architecture and failure semantics

```mermaid
flowchart LR
  S[Linux sensor interface] --> A[Read-only adapter]
  A --> T[Capture transaction]
  T --> E[(Edge state + outbox)]
  E --> H[Signed HTTP batch]
  H --> C[Collector validation]
  C --> D[(Samples + classifier transaction)]
  D --> R[Signed acknowledgement]
  R --> V[Verify exact batch receipt]
  V --> X[Delete acknowledged outbox rows]
  D --> W[Read-only dashboard]
```

## Edge ownership

One spool belongs to one device ID, source and immutable policy. Capture runs in a SQLite `BEGIN IMMEDIATE` transaction that advances the sequence and deterministic classifier and stores the outbox payload together. A failed insert rolls back the classifier and sequence. Successful delivery removes outbox rows but never resets the state’s sequence. A spool must have one device-process owner; no multi-process scheduler or lease is provided.

The queue is bounded at 5,000 unacknowledged events. At capacity, capture pauses and the CLI reports `captured: false`, while delivery attempts continue. Old evidence is not evicted. This deliberately creates an observable capture gap rather than silently losing earlier records; it is not unlimited offline storage. Kernel reads can block according to the driver. The device loop is best-effort, with a five-second network timeout and retry backoff from one to sixty seconds.

## Sensor and classifier semantics

The CPU adapter reads integer millidegrees from an explicit thermal file. The DS18B20 adapter checks the two-line driver format, requires `YES` for the CRC result, and parses signed `t=` millidegrees. Supported ranges are 0–150°C for CPU data and -55–125°C for probe/simulated data; these are parser bounds, not hardware safety limits.

Fault samples contain an enumerated error and a null temperature. They reset consecutive confirmation counters without clearing an already latched alarm. A valid sample at or above the high threshold counts toward a trip; a sample strictly below the clear threshold counts toward clearing. Values between those thresholds reset confirmation counters but preserve a latch. Edge and collector use the same pure classifier; the collector computes its own state from committed ordered events rather than trusting a transmitted classification.

## Delivery contract

The sender submits at most 100 events in increasing sequence order. Its request signature is:

```text
HMAC-SHA256(key, timestamp + newline + device_id + newline + exact_body)
```

The collector verifies the configured key and a five-minute request-time window, independently validates every event, then commits the batch atomically. Matching `(device, seq)` retries are counted and accepted without reinserting data. Different content at an existing sequence, a new sequence gap, or a changed stream source/policy rejects the whole batch. The body is capped at 64 KiB. Errors do not acknowledge any samples.

Successful receipts include the exact accepted sequence list and request-body SHA-256 digest. The response bytes carry an HMAC over `ack` plus newline plus the response body. The sender checks that signature, device and request digest, then verifies that each queued row still matches the submitted payload before deleting rows in a transaction. An unsigned or mismatched success response cannot clear the queue. Redirects are refused so a signed device batch is not forwarded to another endpoint.

The network has **at-least-once delivery attempts**, with idempotent accepted storage for retained sequence keys. It is not a universal exactly-once network protocol. Replaying an authenticated request inside its time window is harmless only when its events match retained receipts. The prototype retains all accepted records up to 50,000 per device; changing retention requires preserving deduplication/sequence guarantees.

## Collector boundaries

The standard-library HTTP server is loopback-first. One SQLite connection is protected with a lock; WAL / FULL transactions update event rows, the current projection and duplicate counters together. It is a lab-scale single-process collector, not a hardened internet-facing ingestion service. It has no tenant identity, automatic key rotation, multi-region replication, admission-rate limiter or production TLS endpoint.

HMAC authenticates but does not encrypt. Plain HTTP off loopback requires an explicit trusted-lab override. A real deployment needs TLS, protected dashboard/metrics access, appropriate rate/concurrency limits, key distribution and operational retention. The read-only dashboard has no device keys, control routes or remote actuation. See [Python’s HMAC interface](https://docs.python.org/3/library/hmac.html) for the underlying comparison primitive.

## Freshness and clock handling

Observation time and collector receipt time are stored separately. Receiver-side freshness becomes stale when the newest observation or receipt is more than 15 seconds old. An observation more than five minutes in the future is marked clock-skewed. This does not repair clock drift or prove the sensor is physically alive. Both machines need reasonably synchronized clocks for request authentication. Old queued observations retain their original times, so backlog arrival does not make old measurements appear newly captured.

In collector mode, queue depth is shown as **Not reported**; the receiver cannot know how many samples remain on a disconnected sender. Only the recorded demo can show its controlled edge state beside collector state. A failed browser poll marks the old snapshot as disconnected/stale rather than retaining a frozen healthy display.

## Recorded evidence versus live data

`demo.py` runs isolated real HTTP exchanges with simulated readings and a controlled clock. Four recordings are serialized for browser playback. Deliberately paused sending is labeled as such; the lost-ack injection occurs after a real collector commit. Separate tests cover a refused connection, collector restart, unsigned acknowledgements and storage-failure rollback. A source fingerprint identifies the Python files that produced the recordings.

The public static build contains only the dashboard and synthetic recordings. A local collector serves the same assets plus its own snapshot endpoint; the browser detects that endpoint and labels the mode. Browser QA also exercises that path through a fake CPU file, never a physical-hardware claim.

Still unverified: target ARM boards, real wiring, physical calibration, electrical failures, SD-card power cuts, prolonged radio outages, sustained load and production deployment hardening. There is no hardware watchdog or physical control loop.
