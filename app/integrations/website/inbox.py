"""The durable website inbox: what the HTTP process writes and service-tick drains.

Accepting (HTTP process, one IMMEDIATE transaction, no provider, no model):
- ``(provider, message_id)`` is the business idempotency: a repeat of the same content returns
  the stored acceptance and changes nothing; the same id with other content is a conflict.
- ``(provider, conversation_id)`` is the conversation: bound to the visitor that opened it, so a
  message can never land in someone else's conversation.

Identity: a verified email is that contact. Anything else is the visitor's own identity, derived
from ``visitor_id`` alone; a typed email or name is kept as an unverified claim for the operator
and never matched. A conversation keeps the identity it started with: a later verified email is
recorded as a claim, not merged, and a different verified email is refused.

Draining (``claim_due`` / ``settle``): CAS + lease, bounded attempts, the same pattern as the AI
enrichment jobs. Stage 6 is idempotent on its own; the claim only keeps two workers from paying
for the same analysis twice.

UNTRUSTED: the body goes to Stage 6 as the customer's text. ``metadata``, name and email claims do
not go to Stage 6 or to any model at all, so they cannot become instructions, and ``page_url`` is
never fetched.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import JsonValue

from app.core.enums import ActorType, Channel, EmailDirection, RefKind
from app.core.models import Actor, AuditEvent, EntityRef
from app.core.models.types import JsonObject
from app.core.validation import WEBSITE_VISITOR_PREFIX, is_email_identity
from app.inbound.models import InboundEnvelope, stable_id
from app.integrations.website.contracts import (
    REPLY_FORMAT,
    WebsiteAcceptedResponse,
    WebsiteMessageRequest,
    WebsiteRepliesResponse,
    WebsiteReply,
)
from app.persistence import Clock, Database, UnitOfWork, WebsiteConversation, WebsiteMessage, WebsiteMessageStatus
from app.persistence.serialization import dumps_json

MAX_ATTEMPTS = 5
LEASE = timedelta(minutes=5)
BASE_BACKOFF = timedelta(minutes=1)
ACTOR = Actor(type=ActorType.SYSTEM, id="website_inbox")


class WebsiteConflictError(Exception):
    """A request contradicts what is stored. ``code`` is public and stable."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class WebsiteNotFoundError(Exception):
    pass


@dataclass(frozen=True)
class WebsiteClaim:
    message: WebsiteMessage
    token: str


def visitor_identity(provider: str, visitor_id: str) -> str:
    return f"{WEBSITE_VISITOR_PREFIX}{stable_id('vis', provider, visitor_id)}"


class WebsiteInbox:
    def __init__(self, db: Database, clock: Clock, *, provider: str, endpoint: str) -> None:
        self._db = db
        self._clock = clock
        self._provider = provider
        self._endpoint = endpoint

    # ---- Accepting ---------------------------------------------------------------------------

    def accept(self, request: WebsiteMessageRequest, *, correlation_id: str) -> WebsiteAcceptedResponse:
        now = self._clock.now()
        key = stable_id("wm", self._provider, request.message_id)
        digest = request.payload_hash()
        with self._db.transaction() as uow:
            existing = uow.website.get_message(key)
            if existing is not None:
                if existing.payload_hash != digest:
                    raise WebsiteConflictError("MESSAGE_ID_REUSED")
                return _accepted(request, duplicate=True)
            conversation = self._conversation(uow, request, now)
            message = WebsiteMessage(
                message_key=key, provider=self._provider, external_message_id=request.message_id,
                conversation_key=conversation.conversation_key, external_conversation_id=request.conversation_id,
                identity=conversation.identity, body=request.message, locale=request.locale, metadata=request.metadata,
                payload_hash=digest, correlation_id=correlation_id, due_at=now, received_at=now, updated_at=now,
            )
            uow.website.add_message(message)
            uow.audit.append(_event(key, "WEBSITE_MESSAGE_ACCEPTED", {
                "channel": Channel.WEBSITE.value, "provider": self._provider, "external_message_id": request.message_id,
                "external_conversation_id": request.conversation_id, "outcome": "ACCEPTED",
            }, correlation_id, now))
        return _accepted(request, duplicate=False)

    def _conversation(self, uow: UnitOfWork, request: WebsiteMessageRequest, now: datetime) -> WebsiteConversation:
        current = uow.website.get_conversation(self._provider, request.conversation_id)
        verified = request.email if request.email_verified else None
        if current is None:
            conversation = WebsiteConversation(
                conversation_key=stable_id("wc", self._provider, request.conversation_id), provider=self._provider,
                external_conversation_id=request.conversation_id, visitor_id=request.visitor_id,
                identity=verified or visitor_identity(self._provider, request.visitor_id),
                claimed_name=request.name, claimed_email=None if verified else request.email, created_at=now, updated_at=now,
            )
            uow.website.add_conversation(conversation)
            return conversation
        if current.visitor_id != request.visitor_id:
            raise WebsiteConflictError("CONVERSATION_BELONGS_TO_ANOTHER_VISITOR")
        if verified is not None and is_email_identity(current.identity) and verified != current.identity:
            raise WebsiteConflictError("CONVERSATION_IDENTITY_MISMATCH")
        name, email = request.name or current.claimed_name, current.claimed_email
        if request.email is not None and request.email != current.identity:
            email = request.email
        if (name, email) == (current.claimed_name, current.claimed_email):
            return current
        updated = WebsiteConversation.model_validate(current.model_dump() | {
            "claimed_name": name, "claimed_email": email, "updated_at": max(now, current.updated_at), "version": current.version + 1})
        uow.website.update_conversation(updated, current.version)
        return updated

    # ---- Draining ----------------------------------------------------------------------------

    def claim_due(self, worker_id: str, *, limit: int) -> tuple[WebsiteClaim, ...]:
        """At most ``limit`` due messages, each held by this worker for one lease. A message
        that keeps taking its worker down stops here, after MAX_ATTEMPTS runs."""
        now = self._clock.now()
        claims: list[WebsiteClaim] = []
        with self._db.transaction() as uow:
            for message in uow.website.list_due(now, limit):
                if message.attempts >= MAX_ATTEMPTS:
                    uow.website.update_message(_bump(message, status=WebsiteMessageStatus.FAILED_FINAL, claim_token=None,
                                                     claimed_by=None, finished_at=now, updated_at=max(now, message.updated_at),
                                                     last_error_code=message.last_error_code or "ATTEMPTS_EXHAUSTED"), message.version)
                    continue
                token = uuid.uuid4().hex
                claimed = _bump(message, status=WebsiteMessageStatus.CLAIMED, claim_token=token, claimed_by=worker_id,
                                attempts=message.attempts + 1, due_at=now + LEASE, updated_at=max(now, message.updated_at))
                uow.website.update_message(claimed, message.version)
                claims.append(WebsiteClaim(claimed, token))
        return tuple(claims)

    def envelope(self, message: WebsiteMessage) -> InboundEnvelope:
        """The provider-neutral Stage 6 contract. The stored body and identities only: no
        metadata, name or claimed email crosses this line."""
        return InboundEnvelope(
            provider=self._provider, provider_message_id=message.external_message_id, channel=Channel.WEBSITE,
            internet_message_id=f"website:{self._provider}:{message.external_message_id}", mailbox=self._endpoint,
            from_address=message.identity, body_text=message.body, received_at=message.received_at,
            provider_thread_ref=message.external_conversation_id, raw_ref=f"website:{message.message_key}",
            raw_hash=message.payload_hash,
        )

    def settle_processed(self, claim: WebsiteClaim, inbound_message_id: str) -> bool:
        now = self._clock.now()
        with self._db.transaction() as uow:
            current = uow.website.get_message(claim.message.message_key)
            if current is None or current.claim_token != claim.token:
                return False  # the lease expired and someone else holds it: their result stands
            uow.website.update_message(_bump(current, status=WebsiteMessageStatus.PROCESSED, claim_token=None, claimed_by=None,
                                             inbound_message_id=inbound_message_id, last_error_code=None, finished_at=now,
                                             updated_at=max(now, current.updated_at)), current.version)
            uow.audit.append(_event(current.message_key, "WEBSITE_MESSAGE_PROCESSED", {
                "channel": Channel.WEBSITE.value, "provider": current.provider, "external_message_id": current.external_message_id,
                "external_conversation_id": current.external_conversation_id, "outcome": "PROCESSED",
            }, current.correlation_id, now))
        return True

    def settle_failed(self, claim: WebsiteClaim, code: str) -> bool:
        now = self._clock.now()
        with self._db.transaction() as uow:
            current = uow.website.get_message(claim.message.message_key)
            if current is None or current.claim_token != claim.token:
                return False
            final = current.attempts >= MAX_ATTEMPTS
            uow.website.update_message(_bump(
                current, status=WebsiteMessageStatus.FAILED_FINAL if final else WebsiteMessageStatus.RETRY_WAIT,
                claim_token=None, claimed_by=None, last_error_code=code, finished_at=now if final else None,
                due_at=now + BASE_BACKOFF * (2 ** (current.attempts - 1)), updated_at=max(now, current.updated_at)), current.version)
        return True

    def settle_rejected(self, claim: WebsiteClaim, code: str) -> bool:
        """Can never succeed: final at once, visible to operations."""
        now = self._clock.now()
        with self._db.transaction() as uow:
            current = uow.website.get_message(claim.message.message_key)
            if current is None or current.claim_token != claim.token:
                return False
            uow.website.update_message(_bump(current, status=WebsiteMessageStatus.FAILED_FINAL, claim_token=None, claimed_by=None,
                                             last_error_code=code, finished_at=now, updated_at=max(now, current.updated_at)),
                                       current.version)
        return True

    # ---- Reading -----------------------------------------------------------------------------

    def replies(self, conversation_id: str, visitor_id: str) -> WebsiteRepliesResponse:
        """Replies delivered to one conversation, oldest first. The visitor must match: a
        conversation id alone never reveals a conversation."""
        with self._db.transaction() as uow:
            conversation = uow.website.get_conversation(self._provider, conversation_id)
            if conversation is None or conversation.visitor_id != visitor_id:
                raise WebsiteNotFoundError(conversation_id)
            thread = uow.threads.get(stable_id("th", "website", self._provider, conversation_id))
            messages = uow.messages.list_by_thread(thread.thread_id) if thread is not None else []
            by_rfc_id = {m.rfc_message_id: m for m in messages}
            replies = []
            for message in messages:
                if message.direction is not EmailDirection.OUTBOUND or message.external_ref is None or message.sent_at is None:
                    continue
                trigger = by_rfc_id.get(message.in_reply_to or "")
                replies.append(WebsiteReply(reply_id=message.external_ref, in_reply_to=trigger.external_ref if trigger else None,
                                            message=message.body_text, format=REPLY_FORMAT,
                                            created_at=message.sent_at.isoformat()))
        return WebsiteRepliesResponse(conversation_id=conversation_id, replies=tuple(replies))

    def counts(self) -> dict[str, int]:
        with self._db.transaction() as uow:
            return uow.website.counts()


def _accepted(request: WebsiteMessageRequest, *, duplicate: bool) -> WebsiteAcceptedResponse:
    return WebsiteAcceptedResponse(message_id=request.message_id, conversation_id=request.conversation_id, duplicate=duplicate)


def _bump(message: WebsiteMessage, **changes: object) -> WebsiteMessage:
    return WebsiteMessage.model_validate(message.model_dump() | changes | {"version": message.version + 1})


def _event(message_key: str, event_type: str, after: JsonObject, correlation_id: str, now: datetime) -> AuditEvent:
    """IDs and codes only: never the body, a claim, metadata or anything from a header."""
    payload: dict[str, JsonValue] = {"event_type": event_type, "before": None, "after": after}
    return AuditEvent(
        event_id=stable_id("ae", "website", message_key, event_type), occurred_at=now, actor=ACTOR, event_type=event_type,
        subject_refs=(EntityRef(kind=RefKind.WEBSITE_MESSAGE, id=message_key),), after=after, correlation_id=correlation_id,
        payload_hash=hashlib.sha256(dumps_json(payload).encode("utf-8")).hexdigest(),
    )
