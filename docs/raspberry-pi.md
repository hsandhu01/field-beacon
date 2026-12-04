# Raspberry Pi setup

This guide targets a **Linux-based Raspberry Pi computer**, not a bare microcontroller firmware environment. It assumes Python 3.10+ and the relevant kernel sysfs interfaces. No physical device was available during development; complete the checks below on the actual board before describing it as hardware-verified.

## First run: no added wiring

Clone the repository on your Pi and inspect its thermal zone:

```sh
git clone https://github.com/hsandhu01/field-beacon.git
cd field-beacon
python3 --version
cat /sys/class/thermal/thermal_zone0/type
cat /sys/class/thermal/thermal_zone0/temp
```

The adapter expects integer millidegrees Celsius, such as `43500` for 43.5°C. Zone numbering/type depends on the kernel and board. Confirm that the selected zone represents the sensor you intend to observe; use `--path` to select a different compatible thermal file. The [Linux thermal sysfs documentation](https://docs.kernel.org/driver-api/thermal/sysfs-api.html) describes zone files.

Create a key, then start the collector:

```sh
python3 -m field_beacon keygen
python3 -m field_beacon collect --device pi-lab-01
```

In another terminal, from the same checkout:

```sh
python3 -m field_beacon run --device pi-lab-01 --source cpu
```

The device prints sequence, pending count, classifier status and delivery status. It never prints the key. The collector dashboard is at **http://127.0.0.1:4210**. If the Pi has no desktop, you can forward that loopback port from your own computer:

```sh
ssh -L 4210:127.0.0.1:4210 YOUR_PI_USER@YOUR_PI_HOST
```

Then open localhost:4210 on your own computer. No tunnel or SSH configuration is installed automatically by the project.

The key file must be shared securely between a separate sender and collector if you run them on different hosts. Keep device IDs consistent on both sides and synchronize device/collector clocks: request authentication requires them to agree within five minutes. Network disconnection does not delete queued records; a timestamp is signed at retry time, while the original observation time is preserved in each event.

## Optional external DS18B20 probe

1. Power off the Pi before wiring. Follow the pinout for your exact probe/module and board; cable colors and breakout arrangements vary. Pi GPIO uses 3.3V logic—do not feed a 5V signal into a GPIO input. See the [official Pi GPIO documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#gpio).
2. Enable the 1-Wire interface using the [official Raspberry Pi configuration workflow](https://www.raspberrypi.com/documentation/computers/configuration.html#enable-or-disable-the-one-wire-interface), then reboot as instructed. Field Beacon does not edit boot configuration or load kernel modules itself.
3. Find your own sensor’s `28-*` entry under `/sys/bus/w1/devices/` and read its `w1_slave` file. Do not substitute another sensor’s ID silently.
4. Confirm the first line reports a valid CRC (`YES`), and the second contains a plausible `t=` millidegree reading. The [kernel w1_therm documentation](https://docs.kernel.org/w1/slaves/w1_therm.html) specifies this format.
5. Use a fresh logical identity/database for the probe instead of mixing it with a CPU-temperature stream:

```sh
# Collector for this probe (separate terminal):
python3 -m field_beacon collect --device pi-probe --database .data/probe-collector.sqlite --port 4211

# Device process, using your real sensor ID:
python3 -m field_beacon run --device pi-probe --source ds18b20 \
  --path /sys/bus/w1/devices/28-YOUR_SENSOR_ID/w1_slave \
  --database .data/probe-edge.sqlite --collector http://127.0.0.1:4211
```

The same local key file is used here for a simple lab setup. Distinct keys per device are preferable for a deployed system. The CLI starts one configured device identity per collector; the collector class can accept an explicit key mapping, but a managed enrollment interface is not implemented.

The adapter checks the driver’s CRC result and parses its retained temperature. It does not independently recompute the sensor’s scratchpad CRC or calibrate the probe. Power-up/conversion problems, clone behavior and driver conversion-success settings still require inspection on the actual sensor. See the kernel documentation rather than treating every CRC-valid number as a calibrated measurement. A temperature of 85°C is not blanket-discarded by this application.

## Background service template

`deploy/field-beacon.service` is an inspectable device-process template. It expects:

- A `fieldbeacon` system user and readable checkout at `/opt/field-beacon`.
- An owner-readable device key at `/var/lib/field-beacon/device.key`.
- A separately running collector reachable at loopback port 4210.
- CPU sysfs read permissions and writable service state storage.

Adapt paths, user, source and collector endpoint before installing the unit. The template runs without root, uses `StateDirectory`, restrictive filesystem settings and an owner-only umask. It is supplied as configuration guidance and has **not** been installed or tested under systemd on a Pi here. No installation script modifies your system.

## Verify on the real device

- Confirm readings agree with the chosen source and units; compare the CPU interface or a suitable reference for a probe.
- Pause the collector while the device runs; check that pending records accumulate on disk, then restart it and confirm recovery.
- Restart the device process with the same spool and verify the sequence continues.
- Disconnect the probe and confirm a sensor fault appears rather than a zero-temperature reading.
- Confirm clocks, permissions, storage health and retention limits before a long run.

These checks establish evidence for your particular board, OS and sensor. They are distinct from the repository’s software-fixture and loopback-network tests.
