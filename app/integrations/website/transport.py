"""Stage 8 transports of the website channel. Two delivery modes behind one contract.

Stage 8 has already decided the reply may go (approval, gates, policy, quota, permit) and owns
idempotency: one ``submit`` is at most one HTTP request, never retried here.

Callback outcome mapping (conservative):
  nothing left the process (target refused, connect failed)   -> NotSubmittedError (Stage 8:
                                                                 NOT_ACCEPTED, retryable)
  2xx                                                         -> ACCEPTED (not proof the visitor saw it)
  408, 425, 429                                               -> NOT_ACCEPTED, retryable
  any other 3xx or 4xx (redirects are never followed)         -> NOT_ACCEPTED, terminal
  5xx, read timeout, lost response, anything else             -> UNKNOWN: never resent

There is no reconciliation endpoint in this contract, so an UNKNOWN stays unresolved for an
operator; the receiver can only be asked by a human. Every attempt of one reply carries the same
``Idempotency-Key``, so a retry after a definite refusal cannot display a reply twice.

The payload holds the website's own ids and the opaque reply id, never an internal id. The subject
of the stored draft is not delivered: a website reply has none.
"""

import json
import socket
import time
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import NewConnectionError

from app.core.enums import Channel
from app.dispatch.transport import NotSubmittedError, TransportOutcome, TransportRequest, TransportResult
from app.integrations.website.contracts import REPLY_FORMAT
from app.integrations.website.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from app.integrations.website.urls import CallbackTargetError, check_resolved_addresses

REPLY_STATUS = "APPROVED_REPLY"
RETRYABLE_STATUS = frozenset({408, 425, 429})
_CONNECT_TIMEOUT_SECONDS = 5


def resolve_host(host: str, port: int) -> tuple[str, ...]:
    return tuple(str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))


def _payload(request: TransportRequest) -> bytes:
    return json.dumps({
        "conversation_id": request.conversation_ref, "reply_id": request.reply_ref, "in_reply_to": request.trigger_ref,
        "message": request.body, "format": REPLY_FORMAT, "status": REPLY_STATUS,
    }, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


class WebsiteCallbackTransport:
    def __init__(self, url: str, secret: str, *, timeout_seconds: int, session: Any, guard_targets: bool,
                 resolver: Callable[[str, int], Iterable[str]] = resolve_host,
                 clock: Callable[[], float] = time.time) -> None:
        self._url = url
        self._secret = secret
        self._timeout = (min(_CONNECT_TIMEOUT_SECONDS, timeout_seconds), timeout_seconds)
        self._session = session
        self._guard_targets = guard_targets
        self._resolver = resolver
        self._clock = clock

    def submit(self, request: TransportRequest) -> TransportResult:
        if request.channel is not Channel.WEBSITE:
            raise NotSubmittedError("WEBSITE_WRONG_CHANNEL")  # never let an email leave through here
        self._check_target()
        body = _payload(request)
        timestamp = str(int(self._clock()))
        headers = {"Content-Type": "application/json", "Idempotency-Key": str(request.reply_ref),
                   TIMESTAMP_HEADER: timestamp, SIGNATURE_HEADER: sign(self._secret, timestamp, body)}
        try:
            response = self._session.post(self._url, data=body, headers=headers, timeout=self._timeout,
                                          allow_redirects=False, stream=True)
        except Exception as exc:  # noqa: BLE001 - classified, never echoed
            return _classify_failure(exc)
        try:
            return _classify_status(int(response.status_code), str(request.reply_ref))
        finally:
            response.close()  # the body is never read

    def _check_target(self) -> None:
        if not self._guard_targets:
            return
        parts = urlsplit(self._url)
        host, port = parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)
        try:
            check_resolved_addresses(self._resolver(host, port))
        except CallbackTargetError as exc:
            raise NotSubmittedError(f"WEBSITE_{exc.code}") from None
        except OSError:
            raise NotSubmittedError("WEBSITE_CALLBACK_HOST_UNRESOLVED") from None


def _classify_status(status: int, reply_id: str) -> TransportResult:
    if 200 <= status < 300:
        return TransportResult(outcome=TransportOutcome.ACCEPTED, reason_code="WEBSITE_CALLBACK_ACCEPTED", provider_message_id=reply_id)
    if 300 <= status < 500:
        return TransportResult(outcome=TransportOutcome.NOT_ACCEPTED, reason_code=f"WEBSITE_CALLBACK_HTTP_{status}",
                               retryable=status in RETRYABLE_STATUS)
    return TransportResult(outcome=TransportOutcome.UNKNOWN, reason_code=f"WEBSITE_CALLBACK_HTTP_{status}")


def _classify_failure(exc: Exception) -> TransportResult:
    if isinstance(exc, requests.ConnectTimeout) or _never_connected(exc):
        raise NotSubmittedError("WEBSITE_CALLBACK_NOT_CONNECTED") from None
    if isinstance(exc, requests.exceptions.SSLError):  # the handshake precedes the request
        raise NotSubmittedError("WEBSITE_CALLBACK_TLS_FAILED") from None
    if isinstance(exc, requests.ReadTimeout):
        return TransportResult(outcome=TransportOutcome.UNKNOWN, reason_code="WEBSITE_CALLBACK_TIMEOUT")
    return TransportResult(outcome=TransportOutcome.UNKNOWN, reason_code="WEBSITE_CALLBACK_RESPONSE_LOST")


def _never_connected(exc: Exception) -> bool:
    if not isinstance(exc, requests.ConnectionError) or isinstance(exc, requests.ReadTimeout):
        return False
    wrapped: Any = exc.args[0] if exc.args else None
    return isinstance(getattr(wrapped, "reason", wrapped), NewConnectionError)  # covers failed name resolution too


class WebsitePollingTransport:
    """No callback configured: the reply is published by Stage 8 recording it in the thread, and
    the website collects it through the signed polling endpoint. ACCEPTED here means "available
    to poll", which needs no request and therefore cannot be UNKNOWN."""

    def submit(self, request: TransportRequest) -> TransportResult:
        if request.channel is not Channel.WEBSITE:
            raise NotSubmittedError("WEBSITE_WRONG_CHANNEL")
        return TransportResult(outcome=TransportOutcome.ACCEPTED, reason_code="WEBSITE_REPLY_PUBLISHED",
                               provider_message_id=str(request.reply_ref))
