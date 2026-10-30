"""The HTTP application. Thin on purpose:

  request -> size bound -> signature -> strict DTO -> abuse limits -> WebsiteInbox -> 202

Route handlers hold no business rule and call no provider. Every error is ``{"error": {"code",
"correlation_id"}}`` with a stable code: no stack trace, path, value or provider detail. Logs carry
IDs and codes; a body, a signature or a secret is never logged. The web process builds no runtime:
it opens the database per request and only ever talks to the inbox.
"""

import asyncio
import logging
import re
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from app.integrations.website.contracts import MAX_BODY_BYTES, WebsiteMessageRequest
from app.integrations.website.inbox import WebsiteConflictError, WebsiteInbox, WebsiteNotFoundError
from app.integrations.website.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, get_payload, verify
from app.persistence import Clock, Database, PersistenceError, SystemClock
from app.persistence.migrations import current_version, latest_version
from app.runtime.config import RuntimeConfig
from app.web.limits import (
    PER_ADDRESS_PER_MINUTE,
    PER_CONVERSATION_PER_MINUTE,
    PER_VISITOR_PER_MINUTE,
    RETRY_AFTER_SECONDS,
    WindowLimiter,
)

LOG = logging.getLogger("app.web")
CORRELATION_HEADER = "X-Correlation-ID"
_CORRELATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_EXTERNAL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_RETRY_AFTER_BUSY_SECONDS = 5
# A client that trickles its body in must not hold a connection for long.
BODY_READ_TIMEOUT_SECONDS = 10
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'", "Cache-Control": "no-store",
}
STATUS_CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, *, retry_after: int | None = None) -> None:
        self.status, self.code, self.retry_after = status, code, retry_after
        super().__init__(code)


def error_response(request: Request, status: int, code: str, *, retry_after: int | None = None) -> JSONResponse:
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return JSONResponse({"error": {"code": code, "correlation_id": _correlation(request)}}, status_code=status, headers=headers)


def _correlation(request: Request) -> str:
    return getattr(request.state, "correlation_id", "-")


async def _bounded_body(request: Request) -> bytes:
    """Never trusts Content-Length: the stream itself is cut off at the bound."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise ApiError(413, "BODY_TOO_LARGE")
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_READ_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    raise ApiError(413, "BODY_TOO_LARGE")
    except TimeoutError:
        raise ApiError(408, "BODY_READ_TIMEOUT") from None
    return bytes(body)


def _client(request: Request) -> str:
    """The direct peer. X-Forwarded-For is client-controlled and is not read."""
    return request.client.host if request.client else "unknown"


def _readiness(database_path: str) -> str | None:
    """A problem code, or None. Read-only, and it never touches a provider."""
    path = Path(database_path)
    if not path.is_file():
        return "DATABASE_MISSING"
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            version = current_version(connection)
        finally:
            connection.close()
    except sqlite3.Error:
        return "DATABASE_UNAVAILABLE"
    return None if version == latest_version() else "SCHEMA_NOT_CURRENT"


def create_app(config: RuntimeConfig, *, clock: Clock | None = None, wall_clock: Callable[[], float] = time.time,
               limiter_now: Callable[[], float] = time.monotonic) -> FastAPI:
    """Pure construction: nothing connects, listens or calls out until a request arrives."""
    website, secret = config.integrations.website, config.secrets.website.shared_secret
    if website.endpoint is None or secret is None:
        raise ValueError("the website channel is not configured")
    endpoint, provider, database_path = website.endpoint, website.slug, config.database_path
    verify_key = secret.get_secret_value()
    clock = clock or SystemClock()
    by_address = WindowLimiter(PER_ADDRESS_PER_MINUTE, now=limiter_now)
    by_visitor = WindowLimiter(PER_VISITOR_PER_MINUTE, now=limiter_now)
    by_conversation = WindowLimiter(PER_CONVERSATION_PER_MINUTE, now=limiter_now)

    docs = config.web.docs_enabled
    app = FastAPI(title="AI Sales Agent website API", version="1", docs_url="/docs" if docs else None, redoc_url=None,
                  openapi_url="/openapi.json" if docs else None)
    if website.allowed_origins:
        # Explicit origins only (a wildcard is refused by the configuration), no cookies. See
        # docs/website-integration.md: the signing secret must never reach a browser, so this is
        # for a signing proxy on the same site.
        app.add_middleware(CORSMiddleware, allow_origins=list(website.allowed_origins), allow_credentials=False,
                           allow_methods=["POST", "GET"],
                           allow_headers=["Content-Type", TIMESTAMP_HEADER, SIGNATURE_HEADER, CORRELATION_HEADER])

    @app.middleware("http")
    async def envelope(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        supplied = request.headers.get(CORRELATION_HEADER, "")
        request.state.correlation_id = supplied if _CORRELATION.fullmatch(supplied) else uuid.uuid4().hex
        started = time.monotonic()
        try:
            response = await call_next(request)
        except ApiError as exc:
            response = error_response(request, exc.status, exc.code, retry_after=exc.retry_after)
        except Exception as exc:  # noqa: BLE001 - the type is logged, nothing is returned
            LOG.error("website_request_failed correlation=%s error=%s", _correlation(request), type(exc).__name__)
            response = error_response(request, 500, "INTERNAL_ERROR")
        response.headers.update(SECURITY_HEADERS)
        response.headers[CORRELATION_HEADER] = _correlation(request)
        route = getattr(request.scope.get("route"), "path", "unmatched")
        LOG.info("website_request method=%s route=%s status=%d correlation=%s duration_ms=%d", request.method, route,
                 response.status_code, _correlation(request), int((time.monotonic() - started) * 1000))
        return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(request, exc.status, exc.code, retry_after=exc.retry_after)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error_response(request, exc.status_code, STATUS_CODES.get(exc.status_code, "REQUEST_REJECTED"))

    def admit(request: Request) -> None:
        if not by_address.allow(_client(request)):
            raise ApiError(429, "RATE_LIMITED", retry_after=RETRY_AFTER_SECONDS)

    def authenticate(request: Request, payload: bytes) -> None:
        problem = verify(verify_key, request.headers.get(TIMESTAMP_HEADER), request.headers.get(SIGNATURE_HEADER), payload,
                         now=wall_clock())
        if problem is not None:
            LOG.warning("website_auth_refused code=%s correlation=%s", problem.value, _correlation(request))
            raise ApiError(401, problem.value)

    async def with_inbox[T](request: Request, work: Callable[[WebsiteInbox], T]) -> T:
        def run() -> T:
            with Database(database_path) as db:
                return work(WebsiteInbox(db, clock, provider=provider, endpoint=endpoint))
        try:
            return await run_in_threadpool(run)
        except PersistenceError as exc:  # busy or not initialized: the sender may repeat the request
            LOG.error("website_store_failed correlation=%s error=%s", _correlation(request), type(exc).__name__)
            raise ApiError(503, "TEMPORARILY_UNAVAILABLE", retry_after=_RETRY_AFTER_BUSY_SECONDS) from None

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        problem = await run_in_threadpool(_readiness, database_path)
        if problem is None:
            return JSONResponse({"status": "ready"})
        return JSONResponse({"status": "not_ready", "code": problem}, status_code=503)

    @app.post("/website/messages", status_code=202)
    async def post_message(request: Request) -> JSONResponse:
        admit(request)
        body = await _bounded_body(request)
        authenticate(request, body)
        try:
            message = WebsiteMessageRequest.model_validate_json(body)
        except ValidationError as exc:
            # Field values, and the names of unknown fields, are the sender's data: never echoed.
            malformed = any(error["type"] == "json_invalid" for error in exc.errors())
            raise ApiError(400 if malformed else 422, "INVALID_JSON" if malformed else "VALIDATION_FAILED") from None
        if not (by_visitor.allow(message.visitor_id) and by_conversation.allow(message.conversation_id)):
            raise ApiError(429, "RATE_LIMITED", retry_after=RETRY_AFTER_SECONDS)
        correlation = _correlation(request)
        try:
            accepted = await with_inbox(request, lambda inbox: inbox.accept(message, correlation_id=correlation))
        except WebsiteConflictError as exc:
            raise ApiError(409, exc.code) from None
        LOG.info("website_message_accepted message=%s conversation=%s duplicate=%s correlation=%s", message.message_id,
                 message.conversation_id, accepted.duplicate, correlation)
        return JSONResponse(accepted.model_dump(mode="json"), status_code=202)

    @app.get("/website/conversations/{conversation_id}/replies")
    async def get_replies(conversation_id: str, request: Request) -> JSONResponse:
        admit(request)
        raw_path = request.scope.get("raw_path") or request.url.path.encode("utf-8")
        query = request.scope.get("query_string") or b""
        target = raw_path.decode("latin-1") + (f"?{query.decode('latin-1')}" if query else "")
        authenticate(request, get_payload("GET", target))
        visitor_id = request.query_params.get("visitor_id", "")
        if not (_EXTERNAL_ID.fullmatch(conversation_id) and _EXTERNAL_ID.fullmatch(visitor_id)):
            raise ApiError(422, "VALIDATION_FAILED")
        try:
            replies = await with_inbox(request, lambda inbox: inbox.replies(conversation_id, visitor_id))
        except WebsiteNotFoundError:  # unknown and foreign conversations look exactly the same
            raise ApiError(404, "NOT_FOUND") from None
        return JSONResponse(replies.model_dump(mode="json"))

    return app
