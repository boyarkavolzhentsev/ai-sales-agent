from typing import Annotated, Self

from pydantic import AwareDatetime, Field, model_validator

from app.core.enums import Channel, EmailDirection
from app.core.models.base import CoreModel
from app.core.models.types import (
    EntityId,
    NonEmptyStr,
    ParticipantAddress,
    Sha256Hex,
    UniqueEntityIds,
    UniqueParticipantAddresses,
    Version,
)


class EmailMessage(CoreModel):
    """One received or sent message, stored as observed. Immutable. The name is historic: on
    the website channel the parties are identities, ``rfc_message_id`` is our own stable key
    and ``subject`` is empty for customer messages."""

    message_id: EntityId
    rfc_message_id: NonEmptyStr
    thread_id: EntityId
    direction: EmailDirection
    mailbox: ParticipantAddress
    from_address: ParticipantAddress
    to_addresses: UniqueParticipantAddresses = ()
    cc_addresses: UniqueParticipantAddresses = ()
    subject: str
    body_text: str
    raw_ref: NonEmptyStr
    raw_hash: Sha256Hex
    in_reply_to: NonEmptyStr | None = None
    # Kept exactly as observed in the header, including any duplicates.
    references: tuple[NonEmptyStr, ...] = ()
    # Raw header values; interpretation happens in the pre-filter.
    auto_submitted: NonEmptyStr | None = None
    list_unsubscribe: NonEmptyStr | None = None
    received_at: AwareDatetime | None = None
    sent_at: AwareDatetime | None = None
    is_bounce: bool = False
    is_auto_generated: bool = False
    channel: Channel = Channel.EMAIL
    # The provider's own id of this message (website: message_id / reply_id). None for email.
    external_ref: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _check_direction_timestamps(self) -> Self:
        if self.direction is EmailDirection.INBOUND and self.received_at is None:
            raise ValueError("inbound email requires received_at")
        if self.direction is EmailDirection.OUTBOUND and self.sent_at is None:
            raise ValueError("outbound email requires sent_at")
        return self


class EmailThread(CoreModel):
    """A conversation grouping. Email: built deterministically from headers. Website:
    identified by (provider, external conversation id), which is ``external_ref``."""

    thread_id: EntityId
    mailbox: ParticipantAddress
    participant_addresses: Annotated[UniqueParticipantAddresses, Field(min_length=1)]
    subject_normalized: str
    lead_id: EntityId | None = None
    message_ids: UniqueEntityIds = ()
    last_inbound_at: AwareDatetime | None = None
    last_outbound_at: AwareDatetime | None = None
    channel: Channel = Channel.EMAIL
    external_ref: NonEmptyStr | None = None
    # Optimistic-concurrency version; incremented by exactly 1 on every persisted update.
    version: Version = 1

    @model_validator(mode="after")
    def _check_channel(self) -> Self:
        if (self.channel is Channel.WEBSITE) != (self.external_ref is not None):
            raise ValueError("external_ref is required for, and only allowed on, a website thread")
        return self
