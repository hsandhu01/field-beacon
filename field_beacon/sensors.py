"""Read Linux sensor interfaces; this module never writes GPIO or device settings."""
import re
from pathlib import Path


class SensorError(Exception):
    pass


def parse_ds18b20(text):
    lines = text.strip().splitlines()
    if len(lines) != 2:
        raise SensorError("malformed_reading")
    header = re.fullmatch(r"(?:[0-9a-fA-F]{2}\s+){9}:\s+crc=[0-9a-fA-F]{2}\s+(YES|NO)", lines[0].strip())
    if not header:
        raise SensorError("malformed_reading")
    if header.group(1) != "YES":
        raise SensorError("crc_failure")
    match = re.search(r"(?:^|\s)t=(-?\d+)(?:\s|$)", lines[1])
    if not match:
        raise SensorError("malformed_reading")
    value = int(match.group(1)) / 1000
    if not -55 <= value <= 125:
        raise SensorError("out_of_range")
    return value


def parse_cpu(text):
    if not re.fullmatch(r"\d+", text.strip()):
        raise SensorError("malformed_reading")
    value = int(text.strip()) / 1000
    if not 0 <= value <= 150:
        raise SensorError("out_of_range")
    return value


def read_sensor(source, path):
    try:
        with Path(path).open(encoding="ascii") as file:
            text = file.read(4097)
        if len(text) > 4096:
            raise SensorError("malformed_reading")
    except FileNotFoundError:
        raise SensorError("missing_sensor") from None
    except (OSError, UnicodeError):
        raise SensorError("read_error") from None
    if source == "ds18b20":
        return parse_ds18b20(text)
    if source == "cpu":
        return parse_cpu(text)
    raise ValueError("Choose a supported hardware adapter.")
