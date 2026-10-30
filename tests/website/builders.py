"""Stage 21 builders: the real HTTP application over a local ASGI client, next to a production
runtime over fakes beneath every provider, sharing one SQLite file like the two real processes.
The website's callback endpoint is a session double. No network: tests/conftest.py blocks sockets."""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests
from fastapi.testclient import TestClient

from app.integrations.website.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, get_payload, sign
from app.web.app import create_app
from tests.deployment.builders import Fakes
from tests.inbound.builders import NOW
from tests.llm_providers.builders import llm_values
from tests.rag.builders import emb_values, intent, knowledge_dir, seeded_db
from tests.telegram.builders import Console, console
from tests.telegram.fakes import ALICE_CHAT

SHARED_SECRET = "test-secret-do-not-use-website-shared-0001"
CALLBACK_SECRET = "test-secret-do-not-use-website-callback-01"
CALLBACK_URL = "https://www.shop.example/agent/replies"
PUBLIC_ADDRESS = "93.184.216.34"


def website_values(**overrides: str | None) -> dict[str, str | None]:
    return {"WEBSITE_PROVIDER": "http", "WEBSITE_SHARED_SECRET": SHARED_SECRET, "WEBSITE_CALLBACK_URL": CALLBACK_URL,
            "WEBSITE_CALLBACK_SECRET": CALLBACK_SECRET} | overrides


def polling_values(**overrides: str | None) -> dict[str, str | None]:
    return website_values(WEBSITE_CALLBACK_URL=None, WEBSITE_CALLBACK_SECRET=None, **overrides)


def public_resolver(host: str, port: int) -> Iterable[str]:
    return (PUBLIC_ADDRESS,)


@dataclass
class CallbackResponse:
    status_code: int = 200
    closed: bool = False

    def close(self) -> None:
        self.closed = True


@dataclass
class CallbackCall:
    url: str
    body: dict[str, Any]
    raw: bytes
    headers: dict[str, str]
    timeout: Any
    allow_redirects: bool


class FakeCallbackSession:
    """The website's callback endpoint: answers with scripted statuses or raises scripted
    exceptions, then 200s. ``received`` models what actually reached the website."""

    def __init__(self, *script: int | BaseException | Callable[[], None]) -> None:
        self.script = list(script)
        self.calls: list[CallbackCall] = []
        self.received: list[CallbackCall] = []

    def post(self, url: str, *, data: bytes, headers: dict[str, str], timeout: Any, allow_redirects: bool, stream: bool) -> CallbackResponse:
        call = CallbackCall(url, json.loads(data), data, dict(headers), timeout, allow_redirects)
        self.calls.append(call)
        item = self.script.pop(0) if self.script else 200
        if callable(item) and not isinstance(item, BaseException):
            item()
            item = 200
        if isinstance(item, BaseException):
            raise item
        if item < 500:
            self.received.append(call)
        return CallbackResponse(item)


def lost_response() -> requests.ConnectionError:
    return requests.ConnectionError("connection reset while reading the response")


def read_timeout() -> requests.ReadTimeout:
    return requests.ReadTimeout("timed out")


def signed_headers(body: bytes, *, at: float, secret: str = SHARED_SECRET) -> dict[str, str]:
    timestamp = str(int(at))
    return {"Content-Type": "application/json", TIMESTAMP_HEADER: timestamp, SIGNATURE_HEADER: sign(secret, timestamp, body)}


def message_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {"conversation_id": "site-conv-1", "message_id": "site-msg-1", "visitor_id": "visitor-1",
                              "message": "How much is the Basic plan?", "metadata": {"page_url": "https://shop.example/pricing"}}
    return {key: value for key, value in (fields | overrides).items() if value is not None}


@dataclass
class Site:
    """The website's backend talking to the HTTP process, plus the agent's scheduled runtime."""

    c: Console
    fakes: Fakes
    callback: FakeCallbackSession
    client: TestClient
    clock_seconds: Callable[[], float]
    tmp_path: Path

    def post(self, **overrides: Any) -> Any:
        body = json.dumps(message_fields(**overrides)).encode("utf-8")
        return self.client.post("/website/messages", content=body, headers=signed_headers(body, at=self.clock_seconds()))

    def get_replies(self, conversation_id: str, visitor_id: str) -> Any:
        target = f"/website/conversations/{conversation_id}/replies?visitor_id={visitor_id}"
        timestamp = str(int(self.clock_seconds()))
        return self.client.get(target, headers={TIMESTAMP_HEADER: timestamp,
                                                SIGNATURE_HEADER: sign(SHARED_SECRET, timestamp, get_payload("GET", target))})

    def ask(self, question: str = "How much is the Basic plan?", *, kind: str = "PRICING_REQUEST", **overrides: Any) -> Any:
        self.fakes.brain.script("IntentClassificationProposal", intent(question, kind))
        return self.post(message=overrides.pop("message", question), **overrides)

    def approve(self) -> None:
        self.c.sync()
        [*_, button] = self.c.telegram.buttons_for(ALICE_CHAT, "Approve")
        self.c.telegram.press(ALICE_CHAT, button)
        assert self.c.sync().outcomes == {"ACTION": 1}

    def tick(self, *, dispatch: bool = False) -> Any:
        return self.c.app.service_tick(dispatch_approved=dispatch)

    def replies(self) -> list[Any]:
        with self.c.db.transaction() as uow:
            messages = [m for lead_id in self.lead_ids_in(uow) for m in uow.outbound.list_by_lead(lead_id)]
        return [m for m in messages if m.kind.value == "REPLY"]

    @staticmethod
    def lead_ids_in(uow: Any) -> list[str]:
        return [r[0] for r in uow._tx.fetch_all("SELECT lead_id FROM leads ORDER BY lead_id")]  # noqa: SLF001

    def lead_ids(self) -> list[str]:
        with self.c.db.transaction() as uow:
            return self.lead_ids_in(uow)

    def unresolved(self) -> int:
        with self.c.db.transaction() as uow:
            return len(uow.dispatch_attempts.list_unresolved())

    def card(self) -> str:
        return [s for s in self.c.telegram.sent if s.chat_id == ALICE_CHAT][-1].text

    def restart(self, after: timedelta = timedelta(0)) -> "Site":
        now = self.c.world.clock.now() + after
        self.c.app.stop()
        self.c = boot_console(self.tmp_path, self.fakes, self.callback, at=now, **self._overrides)
        return self

    _overrides: dict[str, Any] = field(default_factory=dict)


def boot_console(tmp_path: Path, fakes: Fakes, callback: FakeCallbackSession, *, at: datetime = NOW, **overrides: Any) -> Console:
    kb = tmp_path / "kb"
    if not kb.exists():
        seeded_db(tmp_path / "agent.sqlite3", knowledge_dir(tmp_path))
    c = console(tmp_path, gmail=True, at=at, telegram=fakes.telegram, gmail_api=fakes.gmail, llm_session=fakes.brain.session,
                embeddings_session=fakes.vendor.session, website_session=callback, website_resolver=public_resolver,
                MODE="production", KNOWLEDGE_DIR=str(kb), **(llm_values("openai") | emb_values("openai") | website_values() | overrides))
    leads = []
    with c.db.transaction() as uow:
        leads = [r[0] for r in uow._tx.fetch_all("SELECT lead_id FROM leads")]  # noqa: SLF001
    c.world.lead_id = leads[0] if leads else None
    return c


def site(tmp_path: Path, *script: int | BaseException | Callable[[], None], fakes: Fakes | None = None, **overrides: Any) -> Site:
    """A production deployment with the website channel, knowledge indexed, Gmail cursor set."""
    fakes = fakes or Fakes()
    callback = FakeCallbackSession(*script)
    c = boot_console(tmp_path, fakes, callback, **overrides)
    assert c.app.knowledge_index().status.value == "OK"
    assert c.app.email_sync().status.value == "INITIALIZED"
    config = c.app._config  # noqa: SLF001
    seconds = lambda: c.world.clock.now().timestamp()  # noqa: E731
    client = TestClient(create_app(config, clock=c.world.clock, wall_clock=seconds), raise_server_exceptions=False)
    return Site(c=c, fakes=fakes, callback=callback, client=client, clock_seconds=seconds, tmp_path=tmp_path, _overrides=overrides)
