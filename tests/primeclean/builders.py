"""PrimeClean builders: the real knowledge_base/, a production runtime over fakes beneath every provider, and
deterministic multilingual stand-ins for the model. No network and nothing billable.

What the fakes can and cannot prove: they make the model deterministic (how a question is restated, which evidence
a draft cites, which language it is in), so every gate, filter and fail-closed path runs for real. They cannot
measure how well a real model translates or how well real multilingual embeddings retrieve: that is the separate
live validation."""

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.enums import LeadIntent, RefKind
from app.inbound.records import ref
from app.knowledge import ingest_directory
from app.persistence import Database, FrozenClock
from tests.gmail.fakes import customer_email
from tests.inbound.builders import classification
from tests.llm_providers.builders import llm_values
from tests.llm_providers.fakes import Brain, prompts, sections
from tests.primeclean.content import LANGUAGES, RESTATEMENT, TOPICS
from app.llm import SenderIdentity
from app.llm.composer import sign_reply
from tests.rag.builders import emb_values
from tests.rag.fakes import Vendor
from tests.runtime.builders import env
from tests.telegram.builders import Console, console

_ENV = env("unused.sqlite3")
# The configured sender of every PrimeClean test deployment (the runtime test environment).
SENDER = SenderIdentity(sender_name=_ENV["SALES_AGENT_SENDER_NAME"], company_name=_ENV["SALES_AGENT_COMPANY_NAME"])


def signed(reply: str, language: str = "en") -> str:
    """The stored body of an email reply: the model's text plus the application's sign-off in the reply language."""
    return sign_reply(reply, SENDER, language)

ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE = ROOT / "knowledge_base"
PC_NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)  # a Monday inside the send window, inside every review period
LANGUAGE_VALUES = {"KNOWLEDGE_LOCALE": "en", "CONVERSATION_LOCALES": "en,uk,ru,da"}
__all__ = ["KNOWLEDGE", "LANGUAGES", "PC_NOW", "TOPICS", "PrimeClean", "asked", "deployment", "drafting_model", "restate"]


def restate(data: dict[str, Any]) -> dict[str, Any]:
    """A faithful restatement model: each customer question in English, in order."""
    return {"questions": [RESTATEMENT[q] for q in data["questions"]]}


def drafting_model(topic: str, *, override: str | None = None) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Writes the topic's reply in ``reply_language``, citing the evidence it rests on (and nothing else)."""
    def answer(data: dict[str, Any]) -> dict[str, Any]:
        language = data["context"]["reply_language"].split("-")[0]
        grounds = TOPICS[topic]["grounds"]
        cited = [e["evidence_id"] for e in data["evidence"] if any(g in e["excerpt"] for g in grounds)]  # type: ignore[union-attr]
        return {"subject": "PrimeClean", "body": override or TOPICS[topic]["reply"][language],  # type: ignore[index]
                "evidence_ids_used": cited[:3], "proposed_next_step": "ANSWER_QUESTIONS"}
    return answer


def asked(topic: str, language: str, **extra: Any) -> dict[str, Any]:
    question = TOPICS[topic]["asked"][language]  # type: ignore[index]
    payload = json.loads(classification(LeadIntent(str(TOPICS[topic]["intent"])), question).text)
    return payload | {"detected_language": language} | extra


def message_of(topic: str, language: str) -> str:
    return TOPICS[topic].get("message", TOPICS[topic]["asked"])[language]  # type: ignore[union-attr,index]


# ---- Deterministic embeddings over the cleaning domain: one axis per subject, as tests/rag/fakes does for its fixture

AXES: tuple[frozenset[str], ...] = tuple(frozenset(words.split()) for words in (
    "services service provide regular general window windows", "price cost costs much calculated individually calculation",
    "hourly rate rates", "hours outside after schedule working", "years experience market sector",
    "iso certified certificate certification", "insured insurance", "cancellation period", "contract term duration documented",
    "vat prices include", "payment pay invoice cashless days", "expensive", "budget basic package", "later reminder now",
    "interested openness", "already supplier satisfied comparison alternative", "benefit environment productivity",
    "time discuss minutes", "presentation send information", "months gladly", "responsibility contact who",
    "management approval proposal manager", "know registered trust", "doubts quality test trial",
    "staff reliable confidentiality security", "guarantees guarantee",
    "move moves moving", "tax deduction servicefradrag",  # the Sent-mail audit additions
    "refrigerator", "oven", "dishes", "rubbish", "electronics televisions phones computers", "mould", "drains",
    "linen laundry ironing", "included extra standard",  # the standard cleaning plan
    "promotion discount off",  # the first-contact promotion
))


def cleaning_vector(text: str, dims: int) -> list[float]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    vector = [float(sum(word in axis for word in words)) for axis in AXES] + [0.05]
    return (vector + [0.0] * dims)[:dims]


def cleaning_vendor() -> Vendor:
    return Vendor(dims=len(AXES) + 1, vectorize=cleaning_vector)


# ---- A started PrimeClean deployment ------------------------------------------------------------------------------


def primeclean_kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    if not kb.exists():
        shutil.copytree(KNOWLEDGE, kb)
    return kb


def seed(path: Path, kb: Path) -> None:
    with Database(path) as db:
        db.initialize_schema(FrozenClock(PC_NOW))
        with db.transaction() as uow:
            ingest_directory(uow, kb, now=PC_NOW)


@dataclass
class PrimeClean:
    c: Console
    brain: Brain
    vendor: Vendor

    def ask(self, topic: str, language: str, *, message_id: str | None = None, draft: Callable[..., Any] | None = None,
            restatement: Any = None, review: Any = None, subject: str = "Pricing question") -> dict[str, Any]:
        """One customer email through the real Stage 6 (email-sync), with the given question and language."""
        self.brain.script("IntentClassificationProposal", asked(topic, language))
        if language != "en":  # only a conversation outside the knowledge language is restated
            self.brain.script("KnowledgeQuestions", restatement or restate)
        if review is not None:
            self.brain.script("KnowledgeSufficiencyOpinion", review)
        if "reply" in TOPICS[topic] or draft is not None:
            self.brain.script("ReplyDraftProposal", draft or drafting_model(topic))
        rfc = message_id or f"<{topic}-{language}@prospect.example>"
        self.c.gmail.deliver(customer_email(sender=f"buyer-{language}@prospect.example", body=message_of(topic, language),
                                            message_id=rfc, subject=subject))
        result = self.c.app.email_sync()
        assert result.processed == 1, result
        return self.result(rfc)

    def result(self, rfc_message_id: str) -> dict[str, Any]:
        with self.c.db.transaction() as uow:
            message = uow.messages.get_by_rfc_message_id(rfc_message_id)
            assert message is not None
            events = {e.event_type: e.after for e in uow.audit.list_for_subject(ref(RefKind.EMAIL_MESSAGE, message.message_id))}
            final = events["PROCESSING_COMPLETED"]
            outbound = uow.outbound.get(final["outbound_id"]) if final.get("outbound_id") else None
        return {"final": final, "assessed": events.get("KNOWLEDGE_ASSESSED"), "draft": outbound, "message_id": message.message_id}

    def excerpts(self, result: dict[str, Any]) -> dict[str, tuple[str, str]]:
        """evidence id -> (source id, chunk text). The audit record keeps ids only; the text comes from the index."""
        found: dict[str, tuple[str, str]] = {}
        with self.c.db.transaction() as uow:
            for e in result["assessed"]["evidence"]:
                [chunk] = [c for c in uow.knowledge_index.list_chunks(e["source_id"], e["source_version"]) if c.chunk_id == e["chunk_id"]]
                found[e["evidence_id"]] = (e["source_id"], chunk.text)
        return found

    def normalizer_inputs(self) -> list[list[str]]:
        return [sections(prompts(p)[1])["questions"] for p in self.brain.session.posts if "KnowledgeQuestions" in prompts(p)[0]]


def deployment(tmp_path: Path, *, languages: dict[str, str] | None = None, website: bool = False, callback: Any = None,
               **overrides: str | None) -> PrimeClean:
    """Production mode: Gmail, Telegram, an LLM and embeddings over fakes, the real PrimeClean knowledge indexed."""
    kb = primeclean_kb(tmp_path)
    if not (tmp_path / "agent.sqlite3").exists():
        seed(tmp_path / "agent.sqlite3", kb)
    brain, vendor = Brain(), cleaning_vendor()
    values = (llm_values("openai") | emb_values("openai") | {"KNOWLEDGE_DIR": str(kb), "MODE": "production"}
              | (LANGUAGE_VALUES if languages is None else languages) | overrides)
    extra: dict[str, Any] = {}
    if website:
        from tests.website.builders import public_resolver, website_values
        values |= website_values()
        extra = {"website_session": callback, "website_resolver": public_resolver}
    c = console(tmp_path, gmail=True, at=PC_NOW, llm_session=brain.session, embeddings_session=vendor.session, **extra, **values)
    assert c.app.knowledge_index().status.value == "OK"
    assert c.app.email_sync().status.value == "INITIALIZED"
    return PrimeClean(c=c, brain=brain, vendor=vendor)
