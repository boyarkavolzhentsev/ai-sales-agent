"""Stage 22e: the daily limit on distinct recipients of email replies.

A reply to an address that has not been answered today takes a new recipient slot; a further
reply to an address already answered today does not (the per-message limits still apply).

Counted, for the local policy date in the limits' timezone:
- every email REPLY dispatch attempt claimed that day, in any state: an UNKNOWN or CLAIMED
  attempt may have been sent, and a NOT_ACCEPTED one is kept conservatively, as the Stage 3
  ledger keeps FAILED messages;
- every ACTIVE REPLY reservation for that day: by its recipient, or, for a reservation made
  before Stage 22e (no recipient recorded), as a separate recipient of its own, since its
  real recipient cannot be known without mutable contact data (conservative: it may take a
  slot its recipient would share, never fewer slots than real).
Each by the recipient fixed when it was claimed or reserved, never by mutable contact data.
Campaign touches, website replies and conversation follow-ups (Stage 9 REPLY messages a
follow-up job produced, to a person already answered) are not counted and do not take a slot;
their own limits (per conversation and per contact, the daily send limit) apply as before.

Read inside the dispatch claim's IMMEDIATE transaction, so two claims cannot both take the
last slot. Pure counting is separated from gathering for testing.
"""

from collections.abc import Iterable
from datetime import date, datetime

from app.core.enums import Channel, OutboundKind
from app.core.models import OutboundMessage
from app.conversation.ids import FOLLOW_UP_KEY_PREFIX
from app.persistence import UnitOfWork
from app.persistence.records import DispatchAttempt, QuotaReservation, QuotaReservationState
from app.policy.limits import LimitPolicy
from app.policy.models import PolicyCheck, PolicyReason
from app.policy.windows import local_date, local_day_bounds_utc


def recipient_key(address: str) -> str:
    return address.strip().lower()


def counts_as_reply(outbound: OutboundMessage) -> bool:
    """A reply to a customer message: what the unique-recipient limit is about (not a follow-up)."""
    return outbound.kind is OutboundKind.REPLY and not outbound.idempotency_key.startswith(FOLLOW_UP_KEY_PREFIX)


def reply_recipients(
    attempts: Iterable[tuple[DispatchAttempt, OutboundKind]], reservations: Iterable[QuotaReservation], policy_date: date,
) -> frozenset[str]:
    """Distinct recipients of email replies among attempts claimed on ``policy_date`` (the
    caller selects them by day) and ACTIVE reservations for that date."""
    found = {recipient_key(attempt.recipient) for attempt, kind in attempts
             if kind is OutboundKind.REPLY and attempt.channel is Channel.EMAIL}
    for r in reservations:
        if r.kind is OutboundKind.REPLY and r.state is QuotaReservationState.ACTIVE and r.policy_date == policy_date:
            # A legacy reservation without a recipient is its own slot (a key no address can equal).
            found.add(recipient_key(r.recipient) if r.recipient is not None else f"reservation:{r.reservation_id}")
    return frozenset(found)


def reply_recipients_today(uow: UnitOfWork, limits: LimitPolicy, now: datetime) -> frozenset[str]:
    today = local_date(now, limits.timezone)
    start, end = local_day_bounds_utc(today, limits.timezone)
    counted: dict[str, bool] = {}

    def counted_reply(outbound_id: str) -> bool:
        if outbound_id not in counted:
            outbound = uow.outbound.get(outbound_id)
            # A message that cannot be read is counted as a reply: never fewer recipients than real.
            counted[outbound_id] = outbound is None or counts_as_reply(outbound)
        return counted[outbound_id]

    pairs = [(attempt, OutboundKind.REPLY) for attempt in uow.dispatch_attempts.list_claimed_between(start, end)
             if counted_reply(attempt.outbound_id)]
    reservations = [r for r in uow.quota_reservations.list_active_for_date(today) if counted_reply(r.outbound_id)]
    return reply_recipients(pairs, reservations, today)


def evaluate_reply_recipient_limit(recipients_today: frozenset[str], recipient: str, limit: int) -> PolicyCheck | None:
    """A failed check when ``recipient`` would be a new recipient beyond ``limit``."""
    if recipient_key(recipient) in recipients_today or len(recipients_today) < limit:
        return None
    return PolicyCheck(reason=PolicyReason.REPLY_RECIPIENT_LIMIT,
                       detail=f"reply recipients {len(recipients_today)}/{limit}")


def reply_recipient_check(uow: UnitOfWork, limits: LimitPolicy, recipient: str, now: datetime) -> PolicyCheck | None:
    return evaluate_reply_recipient_limit(reply_recipients_today(uow, limits, now), recipient,
                                          limits.max_reply_recipients_per_day)
