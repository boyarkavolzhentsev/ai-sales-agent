"""The customer's established conversation language for a follow-up (Stage 22b.1). Read-only.

Only the customer's own writing establishes a language: the CUSTOMER_LANGUAGE_ASSESSED record
Stage 6 writes when its language gate judged an inbound message (the detected language and
whether the customer's own text positively supported it). The message used is the
conversation's latest inbound message: a follow-up is only due while no newer customer message
exists, so this is the customer's most recent writing. Nothing the application sent (a cold
outreach message, an earlier reply or follow-up) ever establishes a language; an earlier
follow-up's recorded language must only agree with it.

Never a guess: a message processed before the record existed (legacy), a failed or missing
assessment, a language without a follow-up template, a language no longer configured, or a
disagreement with the previous follow-up all leave the language uncertain, and the follow-up
goes to an operator (LANGUAGE_UNCERTAIN) instead of being drafted.
"""

from dataclasses import dataclass

from app.core.enums import EmailDirection, RefKind
from app.core.models import Conversation, EntityRef, OutboundMessage
from app.core.models.types import JsonObject
from app.conversation.drafts import FOLLOW_UP_LANGUAGES
from app.persistence import UnitOfWork

CUSTOMER_LANGUAGE_ASSESSED = "CUSTOMER_LANGUAGE_ASSESSED"  # written by Stage 6 (app.inbound.records.Events)
DRAFT_CREATED = "DRAFT_CREATED"


@dataclass(frozen=True)
class LanguageDecision:
    language: str | None  # the primary tag to write in, or None: uncertain
    problem: str | None  # a stable code when uncertain
    provenance: JsonObject  # where the decision came from (recorded with the draft or escalation)


def _primary(tag: str) -> str:
    return tag.split("-")[0].casefold()


def established_language(uow: UnitOfWork, conversation: Conversation, anchor: OutboundMessage | None,
                         configured: tuple[str, ...]) -> LanguageDecision:
    message_id = conversation.last_inbound_message_id
    provenance: JsonObject = {"source": "CUSTOMER_MESSAGE", "message_id": message_id}
    if message_id is None:
        return LanguageDecision(None, "NO_CUSTOMER_MESSAGE", provenance)
    message = uow.messages.get(message_id)
    if message is None or message.direction is not EmailDirection.INBOUND:
        return LanguageDecision(None, "NO_CUSTOMER_MESSAGE", provenance)
    assessed = [e for e in uow.audit.list_for_subject(EntityRef(kind=RefKind.EMAIL_MESSAGE, id=message_id))
                if e.event_type == CUSTOMER_LANGUAGE_ASSESSED and e.after is not None]
    if not assessed:
        return LanguageDecision(None, "NOT_ESTABLISHED", provenance)  # legacy, or never judged
    record = assessed[0]
    after = record.after or {}
    detected = str(after.get("detected_language") or "")
    provenance |= {"assessment_event_id": record.event_id, "detected_language": detected, "check": after.get("check")}
    if after.get("established") is not True or not detected:
        problem = after.get("problem")
        return LanguageDecision(None, f"CUSTOMER_TEXT_UNCERTAIN:{problem}" if problem else "CUSTOMER_TEXT_UNCERTAIN", provenance)
    language = _primary(detected)
    if language not in FOLLOW_UP_LANGUAGES:
        return LanguageDecision(None, f"UNSUPPORTED_LANGUAGE:{language}", provenance)
    if language not in {_primary(tag) for tag in configured}:
        return LanguageDecision(None, f"NOT_CONFIGURED:{language}", provenance)
    previous = _follow_up_language(uow, anchor)
    if previous is not None:
        provenance |= {"previous_follow_up_outbound_id": anchor.outbound_id if anchor else None}
        if previous != language:
            return LanguageDecision(None, f"CONFLICTING_LANGUAGE:{previous}:{language}", provenance)
    return LanguageDecision(language, None, provenance | {"language": language})


def _follow_up_language(uow: UnitOfWork, anchor: OutboundMessage | None) -> str | None:
    """The language an earlier follow-up (the anchor) was written in, when it was one."""
    if anchor is None:
        return None
    for event in uow.audit.list_for_subject(EntityRef(kind=RefKind.OUTBOUND_MESSAGE, id=anchor.outbound_id)):
        if event.event_type == DRAFT_CREATED and event.after is not None:
            recorded = event.after.get("language")
            if isinstance(recorded, dict) and isinstance(recorded.get("language"), str):
                return str(recorded["language"])
    return None
