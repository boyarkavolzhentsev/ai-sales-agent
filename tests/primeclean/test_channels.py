"""N and O: the Stage 21 website channel and Gmail on the same FINAL PrimeClean knowledge, through Telegram review.
Nothing reaches the customer before an operator approves."""

import json
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.web.app import create_app
from tests.primeclean.builders import TOPICS, PrimeClean, asked, deployment, drafting_model, restate
from tests.telegram.fakes import ALICE_CHAT
from tests.website.builders import FakeCallbackSession, message_fields, signed_headers


def website(tmp_path: Path) -> tuple[PrimeClean, FakeCallbackSession, TestClient]:
    callback = FakeCallbackSession()
    pc = deployment(tmp_path, website=True, callback=callback)
    seconds = lambda: pc.c.world.clock.now().timestamp()  # noqa: E731
    client = TestClient(create_app(pc.c.app._config, clock=pc.c.world.clock, wall_clock=seconds), raise_server_exceptions=False)  # noqa: SLF001
    return pc, callback, client


def post(pc: PrimeClean, client: TestClient, topic: str, language: str, **fields: Any) -> None:
    pc.brain.script("IntentClassificationProposal", asked(topic, language))
    if language != "en":
        pc.brain.script("KnowledgeQuestions", restate)
    if "reply" in TOPICS[topic]:
        pc.brain.script("ReplyDraftProposal", drafting_model(topic))
    body = json.dumps(message_fields(message=TOPICS[topic]["asked"][language], **fields)).encode("utf-8")
    response = client.post("/website/messages", content=body, headers=signed_headers(body, at=pc.c.world.clock.now().timestamp()))
    assert response.status_code == 202, response.text


def assessed(pc: PrimeClean) -> list[dict[str, Any]]:
    with pc.c.db.transaction() as uow:
        rows = uow._tx.fetch_all("SELECT data FROM audit_events WHERE event_type = 'KNOWLEDGE_ASSESSED' ORDER BY occurred_at")  # noqa: SLF001
    return [json.loads(r[0])["after"] for r in rows]


def card(pc: PrimeClean) -> str:
    return [s for s in pc.c.telegram.sent if s.chat_id == ALICE_CHAT][-1].text


def approve_all(pc: PrimeClean) -> None:
    pc.c.sync()
    for button in pc.c.telegram.buttons_for(ALICE_CHAT, "Approve"):
        pc.c.telegram.press(ALICE_CHAT, button)
        pc.c.sync()


def plain_body(raw: bytes) -> str:
    return message_from_bytes(raw, policy=policy.default).get_body(("plain",)).get_content().strip()


@pytest.mark.parametrize("language", ["uk", "da"])
def test_n_website_question_through_review_to_delivery(tmp_path: Path, language: str) -> None:
    pc, callback, client = website(tmp_path)
    post(pc, client, "after_hours", language)
    cycle = pc.c.app.service_tick()
    assert cycle.ok and cycle.website_sync["claimed"] == 1  # type: ignore[index]  # durable inbox -> Stage 6
    [record] = assessed(pc)
    assert record["query"]["locale"] == language and record["retrieval"]["method"] == "SEMANTIC"
    assert record["query"]["original_questions"] == [TOPICS["after_hours"]["asked"][language]]  # restated, original kept
    assert record["query"]["questions"] == [TOPICS["after_hours"]["restated"]]
    assert {"primeclean-faq", "primeclean-services"} <= {e["source_id"] for e in record["evidence"]}
    assert "Channel: WEBSITE" in card(pc) and TOPICS["after_hours"]["reply"][language] in card(pc)
    pc.c.app.service_tick(dispatch_approved=True)
    assert callback.calls == []  # no outbound before approval, even with dispatch allowed
    approve_all(pc)
    pc.c.app.service_tick(dispatch_approved=True)
    [call] = callback.calls
    assert call.body["message"] == TOPICS["after_hours"]["reply"][language] and call.body["in_reply_to"] == "site-msg-1"


@pytest.mark.parametrize("language", ["uk", "da"])
def test_n_an_exact_time_on_the_website_goes_to_an_operator(tmp_path: Path, language: str) -> None:
    pc, callback, client = website(tmp_path)
    post(pc, client, "after_six", language)
    pc.c.app.service_tick(dispatch_approved=True)
    assert "Escalation to review" in card(pc) and "Channel: WEBSITE" in card(pc) and TOPICS["after_six"]["asked"][language] in card(pc)
    assert callback.calls == []


@pytest.mark.parametrize("language", ["uk", "da"])
def test_o_website_and_gmail_use_the_same_knowledge(tmp_path: Path, language: str) -> None:
    pc, callback, client = website(tmp_path)
    post(pc, client, "price", language)
    pc.ask("price", language, message_id="<mail@prospect.example>")
    pc.c.app.service_tick()
    records = assessed(pc)
    assert len(records) == 2
    website_sources, gmail_sources = ({(e["source_id"], e["source_version"]) for e in r["evidence"]} for r in records)
    assert website_sources == gmail_sources and ("primeclean-pricing", 1) in website_sources
    approve_all(pc)
    pc.c.app.service_tick(dispatch_approved=True)
    [call] = callback.calls
    [(raw, _)] = pc.c.gmail.sent_calls
    assert call.body["message"] == TOPICS["price"]["reply"][language]
    assert plain_body(raw).startswith(TOPICS["price"]["reply"][language])


def test_o_an_email_objection_is_answered_in_danish_after_approval(tmp_path: Path) -> None:
    pc = deployment(tmp_path)
    pc.ask("existing_supplier", "da")
    pc.c.sync()
    assert "Channel: EMAIL" in card(pc) and TOPICS["existing_supplier"]["reply"]["da"] in card(pc)
    assert pc.c.gmail.sent_calls == []
    approve_all(pc)
    pc.c.app.service_tick(dispatch_approved=True)
    [(raw, _)] = pc.c.gmail.sent_calls
    assert plain_body(raw).startswith(TOPICS["existing_supplier"]["reply"]["da"])


@pytest.mark.parametrize("language,question", [("en", "Is your staff reliable?"), ("uk", "Чи надійний ваш персонал?"),
                                               ("ru", "Надёжен ли ваш персонал?"), ("da", "Er jeres personale pålideligt?")])
def test_the_held_reliability_guarantee_is_never_customer_evidence(tmp_path: Path, language: str, question: str) -> None:
    from tests.gmail.fakes import customer_email
    pc = deployment(tmp_path)
    pc.brain.script("IntentClassificationProposal", asked("services", language) | {"extracted_questions": [question]})
    if language != "en":
        pc.brain.script("KnowledgeQuestions", {"questions": ["Is your staff reliable?"]})
    pc.c.gmail.deliver(customer_email(sender="s@prospect.example", body=question, message_id="<s@prospect.example>"))
    pc.c.app.email_sync()
    result = pc.result("<s@prospect.example>")
    assert result["final"]["reply_decision"] == "ESCALATE" and result["draft"] is None
    assert all(e["source_id"] != "primeclean-claims-under-review" for e in result["assessed"]["evidence"])
