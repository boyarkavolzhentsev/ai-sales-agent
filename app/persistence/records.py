"""Persistence-infrastructure records that have no core-domain counterpart."""

from datetime import date
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, NonNegativeInt, PositiveInt, StringConstraints, model_validator

from app.core.enums import Channel, OutboundKind, OutboundStatus
from app.core.models.base import CoreModel
from app.core.models.permit import SendPermit
from app.core.models.types import EmailAddress, EntityId, LocaleTag, NonEmptyStr, ParticipantAddress, Sha256Hex, Version
from app.core.validation import ensure_not_before


class IdempotencyRecord(CoreModel):
    """A reserved idempotency key and the operation that reserved it."""

    key: NonEmptyStr
    operation: NonEmptyStr
    created_at: AwareDatetime


class LedgerEntry(CoreModel):
    """Read-only projection of one dispatched outbound message, used for quota counting.

    ``mailbox`` is resolved from persisted facts: the campaign's sending mailbox for
    campaign messages, otherwise the thread's mailbox (replies).
    """

    outbound_id: EntityId
    kind: OutboundKind
    status: OutboundStatus
    contact_id: EntityId
    campaign_id: EntityId | None = None
    mailbox: ParticipantAddress
    sending_at: AwareDatetime


class QuotaReservationState(StrEnum):
    ACTIVE = "ACTIVE"  # slot held; not yet visible in the send ledger
    CONSUMED = "CONSUMED"  # message dispatched; the ledger now counts it
    RELEASED = "RELEASED"  # slot given back without sending


class QuotaReservation(CoreModel):
    """A quota slot held for one outbound message on one local policy date.

    At most one ACTIVE or CONSUMED reservation may exist per outbound message.
    """

    reservation_id: EntityId
    outbound_id: EntityId
    kind: OutboundKind
    policy_date: date
    timezone: NonEmptyStr
    mailbox: ParticipantAddress
    campaign_id: EntityId | None = None
    contact_id: EntityId
    # The address an email reply was reserved for, fixed at reservation time (Stage 22e counts
    # distinct reply recipients by it, never by mutable contact data). None for other messages
    # and for reservations made before Stage 22e.
    recipient: ParticipantAddress | None = None
    state: QuotaReservationState = QuotaReservationState.ACTIVE
    created_at: AwareDatetime
    updated_at: AwareDatetime
    # Optimistic-concurrency version; incremented by exactly 1 on every persisted update.
    version: Version = 1

    @model_validator(mode="after")
    def _check_timestamps(self) -> Self:
        ensure_not_before(self.updated_at, self.created_at, "updated_at", "created_at")
        return self


class KnowledgeFactRecord(CoreModel):
    """One structured fact from a fact document, tied to the chunk that states it."""

    source_id: EntityId
    source_version: Version
    fact_key: NonEmptyStr
    value: NonEmptyStr
    unit: NonEmptyStr | None = None
    chunk_id: EntityId


class DispatchAttemptState(StrEnum):
    CLAIMED = "CLAIMED"  # claim committed; the transport outcome is not recorded (yet)
    ACCEPTED = "ACCEPTED"  # the provider confirmed acceptance (not delivery)
    NOT_ACCEPTED = "NOT_ACCEPTED"  # confirmed not accepted (rejected or failed before submission)
    UNKNOWN = "UNKNOWN"  # submission may have happened; needs reconciliation, never resending


UNRESOLVED_ATTEMPT_STATES = frozenset({DispatchAttemptState.CLAIMED, DispatchAttemptState.UNKNOWN})


class DispatchAttempt(CoreModel):
    """One claimed attempt to hand one outbound message to the email transport.

    Carries the single-use SendPermit that authorized it (issued and consumed when the
    claim committed), the quota reservation that accounts for it, and the exact
    recipient, sender mailbox, content hash and Message-ID that were submitted. History
    is never rewritten: each retry is a new attempt with the next ``attempt_no``.
    """

    attempt_id: EntityId
    outbound_id: EntityId
    attempt_no: PositiveInt
    permit: SendPermit
    reservation_id: EntityId
    recipient: ParticipantAddress
    sender_mailbox: ParticipantAddress
    content_hash: Sha256Hex
    rfc_message_id: NonEmptyStr  # the Message-ID the application generated and submitted (kept as history)
    correlation_id: EntityId
    state: DispatchAttemptState = DispatchAttemptState.CLAIMED
    reason_code: NonEmptyStr | None = None
    retryable: bool = False
    provider_message_id: NonEmptyStr | None = None
    # The Message-ID header the provider actually stored, when it could be read after acceptance.
    # Gmail replaces the submitted one; replies quote this one. None: unknown (acceptance stands).
    provider_rfc_message_id: NonEmptyStr | None = None
    claimed_at: AwareDatetime
    resolved_at: AwareDatetime | None = None
    # Positive acceptance evidence that arrived after this attempt was recorded
    # NOT_ACCEPTED while another attempt of the message was accepted or unresolved. The
    # recorded history stays as it was; this durable evidence blocks every further attempt
    # of the message. It proves this request was accepted, not how many emails arrived.
    late_acceptance_provider_message_id: NonEmptyStr | None = None
    late_acceptance_at: AwareDatetime | None = None
    channel: Channel = Channel.EMAIL
    conversation_ref: NonEmptyStr | None = None  # website: the website's conversation id
    version: Version = 1

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.permit.outbound_id != self.outbound_id or self.permit.content_hash != self.content_hash:
            raise ValueError("the permit must authorize exactly this message and content")
        if self.permit.consumed_at is None:
            raise ValueError("an attempt exists only once its permit was consumed")
        resolved = self.state in (DispatchAttemptState.ACCEPTED, DispatchAttemptState.NOT_ACCEPTED)
        if resolved != (self.resolved_at is not None):
            raise ValueError("resolved_at is required for, and only allowed on, ACCEPTED/NOT_ACCEPTED")
        if (self.state is DispatchAttemptState.ACCEPTED) != (self.provider_message_id is not None):
            raise ValueError("provider_message_id is required for, and only allowed on, ACCEPTED")
        if self.state in (DispatchAttemptState.NOT_ACCEPTED, DispatchAttemptState.UNKNOWN) and self.reason_code is None:
            raise ValueError(f"{self.state} requires reason_code")
        if self.retryable and self.state is not DispatchAttemptState.NOT_ACCEPTED:
            raise ValueError("only a confirmed non-acceptance can be retryable")
        if (self.late_acceptance_provider_message_id is None) != (self.late_acceptance_at is None):
            raise ValueError("late acceptance evidence needs both provider_message_id and time")
        if self.late_acceptance_at is not None and self.state is not DispatchAttemptState.NOT_ACCEPTED:
            raise ValueError("late acceptance evidence is only recorded on a NOT_ACCEPTED attempt")
        ensure_not_before(self.late_acceptance_at, self.claimed_at, "late_acceptance_at", "claimed_at")
        ensure_not_before(self.resolved_at, self.claimed_at, "resolved_at", "claimed_at")
        return self


class MailboxSyncStatus(StrEnum):
    ACTIVE = "ACTIVE"
    # The provider no longer serves changes since the cursor (e.g. Gmail history expired):
    # only an explicit recovery establishes a new cursor; nothing is replayed silently.
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


class MailboxSyncState(CoreModel):
    """The inbound synchronization cursor of one provider mailbox. ``cursor`` is an
    opaque provider position (a Gmail historyId); changes after it are not yet handled.
    Infrastructure only: no token, credential or message content."""

    state_id: EntityId
    provider: NonEmptyStr
    mailbox: EmailAddress
    cursor: NonEmptyStr
    status: MailboxSyncStatus = MailboxSyncStatus.ACTIVE
    # Bumped by every explicit (re)initialization of the cursor.
    generation: PositiveInt = 1
    last_synced_at: AwareDatetime | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    version: Version = 1


class MailboxSyncFailureStatus(StrEnum):
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"


class MailboxSyncFailure(CoreModel):
    """A provider message whose processing failed. Recorded before the cursor moves past
    it, retried by later syncs, never deleted: one bad message neither blocks nor loses
    later mail. Stores the provider message id and an error code only."""

    failure_id: EntityId
    provider: NonEmptyStr
    mailbox: EmailAddress
    provider_message_id: NonEmptyStr
    status: MailboxSyncFailureStatus = MailboxSyncFailureStatus.OPEN
    attempts: PositiveInt = 1
    last_error_code: NonEmptyStr
    first_failed_at: AwareDatetime
    last_failed_at: AwareDatetime
    resolved_at: AwareDatetime | None = None
    version: Version = 1

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.status is MailboxSyncFailureStatus.RESOLVED) != (self.resolved_at is not None):
            raise ValueError("resolved_at is required for, and only allowed on, RESOLVED")
        ensure_not_before(self.last_failed_at, self.first_failed_at, "last_failed_at", "first_failed_at")
        return self


class OperatorChannelState(CoreModel):
    """The update cursor of one operator channel account (a Telegram bot). ``cursor`` is
    the next update offset to read; everything below it was handled. No token."""

    state_id: EntityId
    provider: NonEmptyStr
    account: NonEmptyStr  # the bot's numeric id: rotating its token keeps the cursor
    cursor: NonNegativeInt | None = None
    last_synced_at: AwareDatetime | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    version: Version = 1


class OperatorChannelFailure(CoreModel):
    """An update that could not be processed (append-only). The cursor moves past it: an
    operator action is re-issued by pressing again, never replayed from stored content."""

    failure_id: EntityId
    provider: NonEmptyStr
    account: NonEmptyStr
    update_id: NonNegativeInt
    update_kind: NonEmptyStr
    error_code: NonEmptyStr
    failed_at: AwareDatetime


class NotificationStatus(StrEnum):
    CLAIMED = "CLAIMED"  # a worker holds the lease; nothing submitted yet
    SUBMITTING = "SUBMITTING"  # committed before calling the provider: the outcome may be unknown
    SENT = "SENT"
    FAILED = "FAILED"  # confirmed not delivered: a later pass may claim it again
    UNKNOWN = "UNKNOWN"  # may have been delivered: never resent automatically


class OperatorNotification(CoreModel):
    """One operator card for one actionable item version and one chat, with its delivery
    claim. Only the holder of the current ``claim_token`` may move it on; the row is
    created by the first claim. Delivery: CLAIMED (leased, nothing submitted) ->
    SUBMITTING (committed before the provider is called) -> SENT, FAILED (confirmed not
    delivered: may be claimed again) or UNKNOWN (may have been delivered: never resent
    automatically). An expired CLAIMED lease may be reclaimed; SUBMITTING never is.

    A card belongs to the bot that delivers it (``bot_id``, the bot's numeric id): its buttons
    reach only that bot, so another bot delivers its own card. A record written before
    delivery was bot-specific has no ``bot_id``: its owner is unknown until it is attributed
    explicitly (``operator-cards-attribute``), and until then no bot sends that card again."""

    notification_id: EntityId
    provider: NonEmptyStr
    bot_id: NonEmptyStr | None = None
    chat_id: int
    subject_id: EntityId  # the lead
    action: NonEmptyStr
    plan_fingerprint: NonEmptyStr
    status: NotificationStatus
    claim_token: EntityId
    claimed_by: NonEmptyStr
    claim_count: PositiveInt = 1
    lease_expires_at: AwareDatetime | None = None
    provider_message_id: int | None = None
    last_error_code: NonEmptyStr | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    # Stage 22c: what a delivered (SENT) card shows now, and whether a decision closed it.
    # ``rendered_hash``: SHA-256 of the text and buttons last written to the card (a refresh
    # edits it only when the card would change). ``closed_at`` / ``closed_text``: a decision or
    # refusal closed the card; it is never refreshed again, and a refresh that raced the decision
    # writes ``closed_text`` back. Both are only ever set on a SENT card.
    rendered_hash: Sha256Hex | None = None
    closed_at: AwareDatetime | None = None
    closed_text: NonEmptyStr | None = None
    # Group mode: a picker or a confirmation replaced the card in place; it is not refreshed
    # until "Back" (or a cancel) restores the card.
    showing_picker: bool = False
    version: Version = 1

    @model_validator(mode="after")
    def _consistent(self) -> "OperatorNotification":
        if self.closed_at is not None and self.status is not NotificationStatus.SENT:
            raise ValueError("only a delivered card can be closed")
        if (self.status is NotificationStatus.CLAIMED) != (self.lease_expires_at is not None):
            raise ValueError("lease_expires_at is required for, and only allowed on, CLAIMED")
        if (self.status is NotificationStatus.SENT) != (self.provider_message_id is not None):
            raise ValueError("provider_message_id is required for, and only allowed on, SENT")
        return self


class ConfirmationStatus(StrEnum):
    PENDING = "PENDING"
    USED = "USED"
    CANCELLED = "CANCELLED"


class OperatorConfirmation(CoreModel):
    """A pending terminal action (WON, LOST, DNC) awaiting the same operator's explicit
    confirmation: bound to that operator and chat, the action, the target and the target
    version seen, and short-lived. Survives restarts; never reusable."""

    confirmation_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
    provider: NonEmptyStr
    operator_id: NonEmptyStr
    chat_id: int
    action: NonEmptyStr
    target_id: EntityId
    target_version: PositiveInt
    argument: NonEmptyStr | None = None  # e.g. a LostReason value
    status: ConfirmationStatus = ConfirmationStatus.PENDING
    created_at: AwareDatetime
    expires_at: AwareDatetime
    used_at: AwareDatetime | None = None
    version: Version = 1


class EnrichmentKind(StrEnum):
    QUALIFICATION_EXTRACTION = "QUALIFICATION_EXTRACTION"  # Stage 12 hook
    COMMERCIAL_EXTRACTION = "COMMERCIAL_EXTRACTION"  # Stage 13 hook


class EnrichmentJobStatus(StrEnum):
    PENDING = "PENDING"  # created, not yet run
    CLAIMED = "CLAIMED"  # a worker holds the lease and may call the model
    RETRY_WAIT = "RETRY_WAIT"  # a transient provider failure: claimable again at due_at
    COMPLETED = "COMPLETED"  # the hook applied, replayed or skipped it: never run again
    FAILED_FINAL = "FAILED_FINAL"  # a non-transient failure or attempts exhausted: never run again


class AIEnrichmentJob(CoreModel):
    """The durable AI enrichment of one stored inbound message for one Stage 12/13 hook.
    Only the holder of the current ``claim_token`` may run it or settle it."""

    job_id: EntityId
    kind: EnrichmentKind
    message_id: EntityId
    lead_id: EntityId
    status: EnrichmentJobStatus = EnrichmentJobStatus.PENDING
    due_at: AwareDatetime  # when it may be claimed next (CLAIMED: the lease expiry)
    attempts: NonNegativeInt = 0  # runs started (each one may have made one model call)
    claim_token: EntityId | None = None
    claimed_by: NonEmptyStr | None = None
    last_error_code: NonEmptyStr | None = None  # a stable code, never provider text
    outcome: NonEmptyStr | None = None  # e.g. APPLIED, REPLAYED, SKIPPED:LEAD_CLOSED
    created_at: AwareDatetime
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    version: Version = 1

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        claimed = self.status is EnrichmentJobStatus.CLAIMED
        if claimed != (self.claim_token is not None and self.claimed_by is not None):
            raise ValueError("claim_token and claimed_by are required for, and only allowed on, CLAIMED")
        final = self.status in (EnrichmentJobStatus.COMPLETED, EnrichmentJobStatus.FAILED_FINAL)
        if final != (self.finished_at is not None):
            raise ValueError("finished_at is required for, and only allowed on, a final status")
        return self


class EmbeddingKey(CoreModel):
    """The identity of one stored knowledge embedding: the chunk, the embedding space
    (provider, exact model, requested dimensionality; 0 = native) and the SHA-256 of the
    exact embedded text."""

    chunk_id: EntityId
    provider: NonEmptyStr
    model: NonEmptyStr
    requested_dimensions: NonNegativeInt
    input_hash: Sha256Hex

    @property
    def space(self) -> tuple[str, str, int]:
        return (self.provider, self.model, self.requested_dimensions)


class KnowledgeEmbeddingRecord(CoreModel):
    """One validated, L2-normalized vector (little-endian float32 bytes). Derived from an
    approved chunk and rebuildable; never carries the chunk text."""

    key: EmbeddingKey
    dimensions: PositiveInt
    vector: bytes
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len(self.vector) != 4 * self.dimensions:
            raise ValueError("vector must hold exactly 4 bytes per dimension")
        if self.key.requested_dimensions not in (0, self.dimensions):
            raise ValueError("a requested dimensionality must equal the stored one")
        return self

    def __repr__(self) -> str:  # never dump the vector
        return f"KnowledgeEmbeddingRecord(key={self.key!r}, dimensions={self.dimensions})"


class WebsiteMessageStatus(StrEnum):
    ACCEPTED = "ACCEPTED"  # durably accepted, not yet processed
    CLAIMED = "CLAIMED"  # a worker holds the lease and is running Stage 6
    RETRY_WAIT = "RETRY_WAIT"  # processing failed: claimable again at due_at
    PROCESSED = "PROCESSED"  # Stage 6 finished: never run again
    FAILED_FINAL = "FAILED_FINAL"  # attempts exhausted: visible to operations, never run again


class WebsiteConversation(CoreModel):
    """One website conversation: (provider, external id), bound for good to the visitor who
    opened it and to the participant identity resolved then. ``claimed_*`` is what the visitor
    typed: unverified, shown to the operator, never an identity and never model context."""

    conversation_key: EntityId
    provider: NonEmptyStr
    external_conversation_id: NonEmptyStr
    visitor_id: NonEmptyStr
    identity: ParticipantAddress
    claimed_name: NonEmptyStr | None = None
    claimed_email: NonEmptyStr | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    version: Version = 1


class WebsiteMessage(CoreModel):
    """One inbound website message, durable before the HTTP request is answered. ``body`` is
    UNTRUSTED customer text. ``metadata`` is UNTRUSTED too: stored for the record, never fetched,
    never treated as knowledge, and never passed to a model."""

    message_key: EntityId
    provider: NonEmptyStr
    external_message_id: NonEmptyStr
    conversation_key: EntityId
    external_conversation_id: NonEmptyStr
    identity: ParticipantAddress
    body: NonEmptyStr
    locale: LocaleTag | None = None
    metadata: dict[str, str] = {}
    payload_hash: Sha256Hex
    correlation_id: EntityId
    status: WebsiteMessageStatus = WebsiteMessageStatus.ACCEPTED
    due_at: AwareDatetime  # when it may be claimed next (CLAIMED: the lease expiry)
    attempts: NonNegativeInt = 0
    claim_token: EntityId | None = None
    claimed_by: NonEmptyStr | None = None
    last_error_code: NonEmptyStr | None = None  # a stable code or exception type, never text
    inbound_message_id: EntityId | None = None  # the Stage 6 message, once processed
    received_at: AwareDatetime
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    version: Version = 1

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        claimed = self.status is WebsiteMessageStatus.CLAIMED
        if claimed != (self.claim_token is not None and self.claimed_by is not None):
            raise ValueError("claim_token and claimed_by are required for, and only allowed on, CLAIMED")
        final = self.status in (WebsiteMessageStatus.PROCESSED, WebsiteMessageStatus.FAILED_FINAL)
        if final != (self.finished_at is not None):
            raise ValueError("finished_at is required for, and only allowed on, a final status")
        return self


class TranslationStatus(StrEnum):
    PENDING = "PENDING"  # requested, not yet run
    CLAIMED = "CLAIMED"  # a worker holds the lease and may make one model call (translation or verification)
    VERIFYING = "VERIFYING"  # translated, deterministic checks passed: waits for the semantic verification (never shown)
    RETRY_WAIT = "RETRY_WAIT"  # a transient provider failure: claimable again at due_at (the same step)
    COMPLETED = "COMPLETED"  # translated, every check passed and the independent verification accepted it: shown
    FAILED_FINAL = "FAILED_FINAL"  # a failed check, a rejected or uncertain verification, a changed source, or attempts exhausted


class TranslationFinding(CoreModel):
    """An advisory difference the deterministic checks found (a negation or a condition worded differently): the
    verifier must resolve it explicitly before the translation can be accepted."""

    finding_id: Annotated[str, StringConstraints(pattern=r"^F[0-9]{1,2}$")]
    code: NonEmptyStr
    detail: Annotated[str, StringConstraints(min_length=1, max_length=600)]


class FindingResolution(CoreModel):
    """The verifier's resolution of one finding: whether the meaning is preserved despite the wording."""

    finding_id: Annotated[str, StringConstraints(pattern=r"^F[0-9]{1,2}$")]
    preserved: bool
    explanation: Annotated[str, StringConstraints(max_length=300)] = ""  # model output: audit only, never shown


class TranslationVerification(CoreModel):
    """The independent semantic verification of one candidate translation (Stage 22c hardening): a
    separate model call with its own prompt, comparing the original with the candidate. Accepted only
    when the verdict is FAITHFUL, every point is confirmed and no problem is reported."""

    verdict: Annotated[str, StringConstraints(pattern=r"^(FAITHFUL|NOT_FAITHFUL|UNCERTAIN)$")]
    meaning_preserved: bool
    facts_preserved: bool
    negations_preserved: bool
    nothing_omitted: bool
    nothing_added: bool
    prices_and_conditions_preserved: bool
    problems: tuple[Annotated[str, StringConstraints(max_length=300)], ...] = ()  # model output: audit only, never shown
    finding_resolutions: tuple[FindingResolution, ...] = ()
    accepted: bool
    prompt_id: NonEmptyStr
    prompt_version: NonEmptyStr
    provider_name: NonEmptyStr
    model_name: NonEmptyStr
    output_hash: Sha256Hex
    verified_at: AwareDatetime


class OperatorTranslation(CoreModel):
    """The machine translation of one exact source text for operators (Stage 22c), and the durable
    two-step job that produces it: translate (then deterministic checks), then verify independently.
    Only the holder of the current ``claim_token`` may run or settle a step; each step makes at most
    one model call per claim, so a crash or a provider failure repeats only that step.

    Provenance: ``source_sha256`` is the SHA-256 of the exact text translated; ``source_kind`` /
    ``source_id`` point at the record it was first requested for (a customer message's body or a
    draft's body), which holds the text; both prompts and the model are part of the identity
    (``prompt_version`` is "<translator>+<verifier>"). ``candidate_text`` is the unverified
    translation (never shown); ``translated_text`` exists only on COMPLETED, after every fidelity
    check (``checks``) and the accepted ``verification``."""

    translation_id: EntityId
    source_sha256: Sha256Hex
    source_kind: NonEmptyStr  # EMAIL_MESSAGE (its body) or OUTBOUND_MESSAGE (its body)
    source_id: EntityId
    source_locale: LocaleTag | None = None  # when known (the customer's or the draft's language)
    target_locale: LocaleTag
    prompt_id: NonEmptyStr  # the translator prompt
    prompt_version: NonEmptyStr  # "<translator version>+<verifier version>"
    verifier_prompt_id: NonEmptyStr
    model: NonEmptyStr  # provider:model, as configured
    status: TranslationStatus = TranslationStatus.PENDING
    due_at: AwareDatetime  # when it may be claimed next (CLAIMED: the lease expiry)
    attempts: NonNegativeInt = 0  # translation runs started (each one may have made one model call)
    verify_attempts: NonNegativeInt = 0  # verification runs started
    claim_token: EntityId | None = None
    claimed_by: NonEmptyStr | None = None
    candidate_text: NonEmptyStr | None = None
    translated_text: NonEmptyStr | None = None
    checks: tuple[NonEmptyStr, ...] = ()  # the hard deterministic checks the candidate passed
    findings: tuple[TranslationFinding, ...] = ()  # the advisory differences the verifier had to resolve
    verification: TranslationVerification | None = None
    failure_code: NonEmptyStr | None = None  # a stable code, never provider text
    translator_provider: NonEmptyStr | None = None  # the provider and model that actually translated
    translator_model: NonEmptyStr | None = None
    translator_output_hash: Sha256Hex | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    version: Version = 1

    @property
    def verifying(self) -> bool:
        """The next step is the verification (a candidate exists and nothing is final)."""
        return self.candidate_text is not None and self.translated_text is None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        claimed = self.status is TranslationStatus.CLAIMED
        if claimed != (self.claim_token is not None and self.claimed_by is not None):
            raise ValueError("claim_token and claimed_by are required for, and only allowed on, CLAIMED")
        final = self.status in (TranslationStatus.COMPLETED, TranslationStatus.FAILED_FINAL)
        if final != (self.finished_at is not None):
            raise ValueError("finished_at is required for, and only allowed on, a final status")
        if (self.status is TranslationStatus.COMPLETED) != (self.translated_text is not None):
            raise ValueError("translated_text is required for, and only allowed on, COMPLETED")
        if self.status is TranslationStatus.COMPLETED and (self.verification is None or not self.verification.accepted):
            raise ValueError("a COMPLETED translation needs an accepted verification")
        if self.status is TranslationStatus.VERIFYING and self.candidate_text is None:
            raise ValueError("VERIFYING needs a candidate translation")
        return self
