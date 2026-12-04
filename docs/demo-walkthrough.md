# A five-minute demonstration

1. Open the recorded outage scenario. Point out the explicit replay label and distinction between edge queue depth and collector observations. Scrub to a paused-delivery frame where the receiver is stale.
2. Advance to the lost acknowledgement and recovery. Explain why the collector can commit while the edge still holds the same samples, and why retrying them does not create duplicates.
3. Open the sensor-fault scenario. Show the missing temperature and chart gap, preserved last-valid reading and distinct fault state. Explain that a fault must not fabricate a zero or clear a thermal latch.
4. Run `python3 -m field_beacon demo` and the tests. Trace the outbox transaction, request/receipt signatures and sequence check. Show a database rollback or restart test.
5. Explain the CPU and DS18B20 adapters and the real Pi setup guide. If demonstrating on your own verified Pi, use its collector dashboard and identify its actual source. If no hardware is connected, say so and keep the recording labeled as a simulation.
6. Discuss the boundaries: local prototype collector, no equipment control, finite retention, hardware validation outstanding, and the TLS/provisioning/retention work required for a production deployment.
