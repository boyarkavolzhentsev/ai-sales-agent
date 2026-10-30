"""Items 14-17, 53, 64: one submit is at most one bounded request, and every provider answer maps
to a Stage 8 outcome conservatively."""

import json
from typing import Any

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from app.core.enums import Channel
from app.dispatch.transport import NotSubmittedError, TransportOutcome, TransportRequest
from app.integrations.website.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from app.integrations.website.transport import WebsiteCallbackTransport, WebsitePollingTransport
from tests.website.builders import CALLBACK_SECRET, CALLBACK_URL, FakeCallbackSession, public_resolver


def website_request(**overrides: Any) -> TransportRequest:
    return TransportRequest(**({
        "request_id": "da_1", "rfc_message_id": "website:attempt:da_1", "sender_mailbox": "website:http",
        "sender_name": "Example Seller", "recipient": "website-visitor:vis_1", "subject": "Re: Pricing question",
        "body": "The Basic plan costs 79 EUR per month.", "channel": Channel.WEBSITE, "conversation_ref": "site-conv-1",
        "trigger_ref": "site-msg-1", "reply_ref": "wr_1"} | overrides))


def email_request() -> TransportRequest:
    return TransportRequest(request_id="da_1", rfc_message_id="<a@b.example>", sender_mailbox="sales@example.com",
                            sender_name="Example Seller", recipient="buyer@prospect.example", subject="Hi", body="Hello")


def transport(session: Any, **overrides: Any) -> WebsiteCallbackTransport:
    options: dict[str, Any] = {"timeout_seconds": 10, "session": session, "guard_targets": True, "resolver": public_resolver,
                               "clock": lambda: 1_800_000_000.0}
    return WebsiteCallbackTransport(CALLBACK_URL, CALLBACK_SECRET, **(options | overrides))


def test_one_signed_bounded_request_without_redirects() -> None:
    session = FakeCallbackSession(200)
    result = transport(session).submit(website_request())
    assert (result.outcome, result.provider_message_id) == (TransportOutcome.ACCEPTED, "wr_1")
    [call] = session.calls
    assert call.allow_redirects is False and call.timeout == (5, 10)
    assert call.headers[SIGNATURE_HEADER] == sign(CALLBACK_SECRET, call.headers[TIMESTAMP_HEADER], call.raw)
    assert call.headers["Idempotency-Key"] == "wr_1"
    assert json.loads(call.raw) == {"conversation_id": "site-conv-1", "format": "text/plain", "in_reply_to": "site-msg-1",
                                    "message": "The Basic plan costs 79 EUR per month.", "reply_id": "wr_1", "status": "APPROVED_REPLY"}


@pytest.mark.parametrize("status,outcome,retryable", [
    (200, TransportOutcome.ACCEPTED, False), (201, TransportOutcome.ACCEPTED, False), (204, TransportOutcome.ACCEPTED, False),
    (301, TransportOutcome.NOT_ACCEPTED, False), (302, TransportOutcome.NOT_ACCEPTED, False), (307, TransportOutcome.NOT_ACCEPTED, False),
    (400, TransportOutcome.NOT_ACCEPTED, False), (401, TransportOutcome.NOT_ACCEPTED, False), (404, TransportOutcome.NOT_ACCEPTED, False),
    (408, TransportOutcome.NOT_ACCEPTED, True), (425, TransportOutcome.NOT_ACCEPTED, True), (429, TransportOutcome.NOT_ACCEPTED, True),
    (500, TransportOutcome.UNKNOWN, False), (502, TransportOutcome.UNKNOWN, False), (503, TransportOutcome.UNKNOWN, False),
])
def test_status_mapping(status: int, outcome: TransportOutcome, retryable: bool) -> None:
    result = transport(FakeCallbackSession(status)).submit(website_request())
    assert (result.outcome, result.retryable) == (outcome, retryable)
    assert result.reason_code.startswith("WEBSITE_CALLBACK_")


def test_a_redirect_is_a_refusal_and_is_not_followed() -> None:
    session = FakeCallbackSession(302)
    assert transport(session).submit(website_request()).outcome is TransportOutcome.NOT_ACCEPTED
    assert len(session.calls) == 1 and session.calls[0].allow_redirects is False


@pytest.mark.parametrize("failure", [requests.ConnectTimeout("no"), requests.ConnectionError(MaxRetryError(None, "/", NewConnectionError(None, "no"))),
                                     requests.exceptions.SSLError("bad certificate")])
def test_a_request_that_never_left_is_not_submitted(failure: Exception) -> None:
    with pytest.raises(NotSubmittedError):
        transport(FakeCallbackSession(failure)).submit(website_request())


@pytest.mark.parametrize("failure", [requests.ReadTimeout("slow"), requests.ConnectionError("reset"), requests.exceptions.ChunkedEncodingError("cut"),
                                     RuntimeError("anything else")])
def test_a_request_that_may_have_arrived_is_unknown(failure: Exception) -> None:
    result = transport(FakeCallbackSession(failure)).submit(website_request())
    assert result.outcome is TransportOutcome.UNKNOWN and "reset" not in result.reason_code and "slow" not in result.reason_code


@pytest.mark.parametrize("addresses", [("10.0.0.1",), ("127.0.0.1",), ("169.254.169.254",), ("93.184.216.34", "192.168.0.1"), ()])
def test_a_hostname_resolving_inside_is_never_contacted(addresses: tuple[str, ...]) -> None:
    session = FakeCallbackSession()
    with pytest.raises(NotSubmittedError):
        transport(session, resolver=lambda host, port: addresses).submit(website_request())
    assert session.calls == []


def test_a_failed_lookup_is_not_submitted() -> None:
    def resolver(host: str, port: int) -> tuple[str, ...]:
        raise OSError("no such host")
    with pytest.raises(NotSubmittedError):
        transport(FakeCallbackSession(), resolver=resolver).submit(website_request())


def test_the_opt_in_skips_the_lookup_only() -> None:
    def resolver(host: str, port: int) -> tuple[str, ...]:
        raise AssertionError("must not resolve")
    session = FakeCallbackSession(200)
    assert transport(session, guard_targets=False, resolver=resolver).submit(website_request()).outcome is TransportOutcome.ACCEPTED


def test_an_email_can_never_leave_through_the_website() -> None:
    session = FakeCallbackSession()
    with pytest.raises(NotSubmittedError):
        transport(session).submit(email_request())
    with pytest.raises(NotSubmittedError):
        WebsitePollingTransport().submit(email_request())
    assert session.calls == []


def test_website_references_are_required_and_only_for_the_website() -> None:
    with pytest.raises(ValueError):
        website_request(reply_ref=None)
    with pytest.raises(ValueError):
        TransportRequest(**(email_request().model_dump() | {"reply_ref": "wr_1"}))


def test_polling_delivery_makes_no_request_and_cannot_be_unknown() -> None:
    result = WebsitePollingTransport().submit(website_request())
    assert (result.outcome, result.provider_message_id) == (TransportOutcome.ACCEPTED, "wr_1")
