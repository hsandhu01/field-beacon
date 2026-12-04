"""Authenticated telemetry delivery. Request receipts make matching retries harmless."""
import hashlib
import hmac
import ipaddress
import re
import time
import urllib.parse
import urllib.request

from .core import canonical


def signature(key, device, timestamp, body):
    return hmac.new(key, str(timestamp).encode() + b"\n" + device.encode() + b"\n" + body, hashlib.sha256).hexdigest()


def validate_url(url, allow_http=False):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ValueError("Use a collector HTTP(S) origin without credentials or query parameters.")
    try:
        local = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        local = parsed.hostname == "localhost"
    if parsed.scheme == "http" and not local and not allow_http:
        raise ValueError("Non-loopback HTTP requires --allow-http for a trusted lab network; use HTTPS otherwise.")
    return url.rstrip("/")


def flush(spool, origin, key, now=None, allow_http=False, lose_ack=False):
    origin = validate_url(origin, allow_http)
    events = spool.pending()
    if not events:
        return {"sent": 0, "duplicates": 0}
    body = canonical({"events": events})
    timestamp = int(time.time() if now is None else now)
    device = spool.binding["device"]
    request = urllib.request.Request(origin + "/api/ingest", data=body, headers={"Content-Type": "application/json", "X-Beacon-Device": device, "X-Beacon-Time": str(timestamp), "X-Beacon-Signature": signature(key, device, timestamp, body)}, method="POST")
    # Redirects must not carry a device's signed payload or authentication headers elsewhere.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    import json
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=5) as response:
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Collector acknowledgement exceeds the supported size.")
        expected_ack = hmac.new(key, b"ack\n" + raw, hashlib.sha256).hexdigest()
        received_ack = response.headers.get("X-Beacon-Ack", "")
        if not re.fullmatch(r"[0-9a-f]{64}", received_ack) or not hmac.compare_digest(received_ack, expected_ack):
            raise ValueError("Collector acknowledgement signature is invalid.")
        result = json.loads(raw)
    if lose_ack:
        raise TimeoutError("Demonstration: response lost after collector commit.")
    if result.get("device") != device or result.get("batch_digest") != hashlib.sha256(body).hexdigest():
        raise ValueError("Collector acknowledged another device.")
    spool.acknowledge(events, result.get("accepted"))
    return {"sent": len(events), "duplicates": result.get("duplicates", 0)}
