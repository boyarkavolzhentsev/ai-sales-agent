"""HMAC-SHA256 request signing, both directions. Pure: no I/O, no clock of its own.

    signature = hex(HMAC-SHA256(secret, timestamp + "." + payload))

The payload of a POST is its exact raw body. A GET has no body, so its payload is
``"<METHOD> <path>?<query>"``: without that, a signature over an empty body would be valid for
every conversation. Comparison is constant time. The timestamp limits how long a captured
request stays valid; ``message_id`` idempotency makes a replay inside that window harmless.
"""

import hashlib
import hmac
from enum import StrEnum

TIMESTAMP_HEADER = "X-Sales-Agent-Timestamp"
SIGNATURE_HEADER = "X-Sales-Agent-Signature"
# How far a timestamp may differ from our clock, in either direction.
MAX_CLOCK_SKEW_SECONDS = 300
_MAX_TIMESTAMP_DIGITS = 12
_SIGNATURE_HEX_CHARS = 64


class SignatureProblem(StrEnum):
    MISSING = "SIGNATURE_MISSING"
    MALFORMED = "SIGNATURE_MALFORMED"
    INVALID = "SIGNATURE_INVALID"
    STALE = "TIMESTAMP_STALE"
    FUTURE = "TIMESTAMP_IN_FUTURE"


def sign(secret: str, timestamp: str, payload: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + payload, hashlib.sha256).hexdigest()


def get_payload(method: str, target: str) -> bytes:
    """What a body-less request signs: its method and exact path and query."""
    return f"{method.upper()} {target}".encode("utf-8")


def verify(secret: str, timestamp: str | None, signature: str | None, payload: bytes, *, now: float) -> SignatureProblem | None:
    """None when the request is authentic and fresh. Freshness is judged first only because it
    needs no secret; every malformed input is refused before any HMAC is computed."""
    if not timestamp or not signature:
        return SignatureProblem.MISSING
    if not (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= _MAX_TIMESTAMP_DIGITS):
        return SignatureProblem.MALFORMED
    if len(signature) != _SIGNATURE_HEX_CHARS or not signature.isascii():
        return SignatureProblem.MALFORMED
    age = now - int(timestamp)
    if age > MAX_CLOCK_SKEW_SECONDS:
        return SignatureProblem.STALE
    if age < -MAX_CLOCK_SKEW_SECONDS:
        return SignatureProblem.FUTURE
    if not hmac.compare_digest(sign(secret, timestamp, payload), signature.lower()):
        return SignatureProblem.INVALID
    return None
