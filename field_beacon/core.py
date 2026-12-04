"""Shared schema and deterministic alarm policy for edge and collector."""
import hashlib
import json
import math
import re
from datetime import datetime, timezone

ERRORS = {"missing_sensor", "crc_failure", "malformed_reading", "out_of_range", "read_error"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def utc(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value):
        raise ValueError("Use an ISO UTC timestamp with a Z suffix.")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.utcoffset().total_seconds() != 0:
        raise ValueError("Timestamp must use UTC.")
    return parsed.timestamp()


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def policy(source):
    return {"high_c": 80.0, "clear_c": 75.0, "trip_samples": 3, "clear_samples": 2} if source == "cpu" else {"high_c": 30.0, "clear_c": 28.0, "trip_samples": 3, "clear_samples": 2}


def validate_policy(value):
    if not isinstance(value, dict) or set(value) != {"high_c", "clear_c", "trip_samples", "clear_samples"}:
        raise ValueError("Invalid policy fields.")
    for key in ("high_c", "clear_c"):
        if type(value[key]) not in (int, float) or not math.isfinite(value[key]) or not -55 <= value[key] <= 150:
            raise ValueError("Policy thresholds must be finite supported temperatures.")
    if value["clear_c"] >= value["high_c"]:
        raise ValueError("Clear threshold must be below trip threshold.")
    for key in ("trip_samples", "clear_samples"):
        if type(value[key]) is not int or not 1 <= value[key] <= 20:
            raise ValueError("Policy sample counts must be 1–20.")
    return value


def validate_event(value):
    keys = {"device", "seq", "at", "source", "temperature_c", "error", "policy"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("Unexpected telemetry fields.")
    if not isinstance(value["device"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value["device"]):
        raise ValueError("Invalid device ID.")
    if type(value["seq"]) is not int or not 1 <= value["seq"] <= 2**53 - 1:
        raise ValueError("Invalid device sequence.")
    utc(value["at"])
    if not isinstance(value["source"], str) or value["source"] not in {"simulated", "ds18b20", "cpu"}:
        raise ValueError("Invalid sensor source.")
    if value["error"] is not None:
        if not isinstance(value["error"], str) or value["error"] not in ERRORS or value["temperature_c"] is not None:
            raise ValueError("Fault samples need a known error and no fabricated temperature.")
    else:
        temperature = value["temperature_c"]
        low, high = (0, 150) if value["source"] == "cpu" else (-55, 125)
        if type(temperature) not in (int, float) or not math.isfinite(temperature) or not low <= temperature <= high:
            raise ValueError("Invalid sensor temperature.")
    validate_policy(value["policy"])
    return value


def initial_state():
    return {"alarm": False, "status": "awaiting", "hot_count": 0, "cool_count": 0, "last_valid_c": None, "last_valid_at": None, "seq": 0}


def advance(previous, event):
    validate_event(event)
    if event["seq"] != previous["seq"] + 1:
        raise ValueError("Non-contiguous device sequence.")
    state = dict(previous)
    state["seq"] = event["seq"]
    rules = event["policy"]
    if event["error"]:
        state.update(status="sensor_fault", hot_count=0, cool_count=0)
        return state
    temperature = event["temperature_c"]
    state.update(last_valid_c=temperature, last_valid_at=event["at"])
    if temperature >= rules["high_c"]:
        state["hot_count"] += 1
        state["cool_count"] = 0
        if state["hot_count"] >= rules["trip_samples"]:
            state["alarm"] = True
    elif temperature < rules["clear_c"]:
        state["cool_count"] += 1
        state["hot_count"] = 0
        if state["cool_count"] >= rules["clear_samples"]:
            state["alarm"] = False
    else:
        state.update(hot_count=0, cool_count=0)
    state["status"] = "thermal_alarm" if state["alarm"] else "healthy"
    return state
