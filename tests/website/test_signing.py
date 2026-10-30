"""Item 67: the HMAC scheme, both directions, and what it must refuse."""

import hashlib
import hmac

import pytest

from app.integrations.website import signing
from app.integrations.website.signing import MAX_CLOCK_SKEW_SECONDS, SignatureProblem, get_payload, sign, verify

SECRET = "test-secret-do-not-use-website-shared-0001"
NOW = 1_800_000_000.0
BODY = b'{"message":"How much is the Basic plan?"}'
STAMP = str(int(NOW))


def test_the_documented_formula() -> None:
    expected = hmac.new(SECRET.encode(), f"{STAMP}.".encode() + BODY, hashlib.sha256).hexdigest()
    assert sign(SECRET, STAMP, BODY) == expected
    assert verify(SECRET, STAMP, expected, BODY, now=NOW) is None


@pytest.mark.parametrize("timestamp,signature,problem", [
    (None, "a" * 64, SignatureProblem.MISSING), (STAMP, None, SignatureProblem.MISSING), ("", "", SignatureProblem.MISSING),
    ("not-a-number", "a" * 64, SignatureProblem.MALFORMED), ("-1", "a" * 64, SignatureProblem.MALFORMED),
    ("1" * 13, "a" * 64, SignatureProblem.MALFORMED), ("١٢٣", "a" * 64, SignatureProblem.MALFORMED),
    (STAMP, "short", SignatureProblem.MALFORMED), (STAMP, "é" * 64, SignatureProblem.MALFORMED),
    (STAMP, "a" * 64, SignatureProblem.INVALID),
])
def test_missing_malformed_and_wrong_signatures_are_refused(timestamp: str | None, signature: str | None, problem: SignatureProblem) -> None:
    assert verify(SECRET, timestamp, signature, BODY, now=NOW) is problem


def test_a_changed_body_a_changed_timestamp_and_another_secret_all_fail() -> None:
    good = sign(SECRET, STAMP, BODY)
    assert verify(SECRET, STAMP, good, BODY + b" ", now=NOW) is SignatureProblem.INVALID
    assert verify(SECRET, str(int(NOW) + 1), good, BODY, now=NOW) is SignatureProblem.INVALID
    assert verify(SECRET + "x", STAMP, good, BODY, now=NOW) is SignatureProblem.INVALID


def test_the_timestamp_window_closes_in_both_directions() -> None:
    def at(offset: int) -> SignatureProblem | None:
        stamp = str(int(NOW) + offset)
        return verify(SECRET, stamp, sign(SECRET, stamp, BODY), BODY, now=NOW)
    assert at(0) is None and at(-MAX_CLOCK_SKEW_SECONDS) is None and at(MAX_CLOCK_SKEW_SECONDS) is None
    assert at(-MAX_CLOCK_SKEW_SECONDS - 1) is SignatureProblem.STALE
    assert at(MAX_CLOCK_SKEW_SECONDS + 1) is SignatureProblem.FUTURE


def test_the_comparison_is_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    real = hmac.compare_digest
    monkeypatch.setattr(signing.hmac, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
    verify(SECRET, STAMP, sign(SECRET, STAMP, BODY), BODY, now=NOW)
    verify(SECRET, STAMP, "0" * 64, BODY, now=NOW)
    assert len(calls) == 2


def test_a_get_signature_covers_the_exact_target() -> None:
    mine = get_payload("GET", "/website/conversations/a/replies?visitor_id=v")
    theirs = get_payload("GET", "/website/conversations/b/replies?visitor_id=v")
    assert verify(SECRET, STAMP, sign(SECRET, STAMP, mine), theirs, now=NOW) is SignatureProblem.INVALID
