"""Stage 22e: the daily limit on distinct recipients of email replies
(``SALES_AGENT_MAX_REPLY_RECIPIENTS_PER_DAY``, default 100).

A reply to a new recipient beyond the limit is held at the claim (REPLY_RECIPIENT_LIMIT): the
message stays OPERATOR_APPROVED with no attempt, no reservation and no transport call. A
recipient already answered today does not count again. Counting uses the recipient fixed on
each attempt (and on ACTIVE reservations), over the local day of the limits' timezone, and
every attempt claimed that day counts whatever its outcome."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.core.enums import Channel, OutboundKind, OutboundStatus
from app.dispatch import DispatchOutcome, DispatchResult, FakeBehavior, FakeEmailTransport
from app.persistence import Database, DispatchAttempt, FrozenClock, QuotaReservation, QuotaReservationState
from app.core.enums import DNCReason, DNCScope, RefKind
from app.core.models import DoNotContactEntry, EntityRef
from app.policy import GlobalDailyLimits, KillSwitchState, LimitPolicy, MailboxLimits, PolicyReason, ScopedDailyLimits
from app.policy.windows import local_date
from app.policy.models import REASON_DECISIONS
from app.policy.recipients import evaluate_reply_recipient_limit, recipient_key, reply_recipients, reply_recipients_today
from app.runtime import ConfigError, load_config
from tests.dispatch.builders import approved_reply, dispatcher, send, snapshot, state
from tests.dispatch.test_concurrency_and_boundaries import run_concurrently
from tests.inbound.builders import MAILBOX, NOW, SENDER
from tests.policy import builders as policy
from tests.runtime.builders import env

LIMIT = PolicyReason.REPLY_RECIPIENT_LIMIT.value
B, C = "second@other.example", "third@another.example"
COPENHAGEN = "Europe/Copenhagen"


def limits(recipients: int, **overrides: object) -> LimitPolicy:
    return policy.limits(sends=10, new_contacts=10).model_copy(update={"max_reply_recipients_per_day": recipients, **overrides})


def blocked_untouched(db: Database, outbound_id: str, result: DispatchResult) -> None:
    assert (result.outcome, result.reason_codes) == (DispatchOutcome.BLOCKED, (LIMIT,))
    current = state(db, outbound_id)
    assert current.outbound.status is OutboundStatus.OPERATOR_APPROVED
    assert (current.attempts, current.reservations) == ([], [])


# ---- Configuration ---------------------------------------------------------------------------------------------


def test_the_limit_defaults_to_100_and_is_configurable(tmp_path: Path) -> None:
    assert load_config(env(tmp_path / "db.sqlite3"), now=NOW).limits.max_reply_recipients_per_day == 100
    assert load_config(env(tmp_path / "db.sqlite3", MAX_REPLY_RECIPIENTS_PER_DAY="7"), now=NOW).limits.max_reply_recipients_per_day == 7
    assert load_config(env(tmp_path / "db.sqlite3", MAX_REPLY_RECIPIENTS_PER_DAY="0"), now=NOW).limits.max_reply_recipients_per_day == 0


@pytest.mark.parametrize("value", ["-1", "abc", "1.5"])
def test_an_invalid_limit_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(env(tmp_path / "db.sqlite3", MAX_REPLY_RECIPIENTS_PER_DAY=value), now=NOW)
    assert any("MAX_REPLY_RECIPIENTS_PER_DAY" in problem for problem in error.value.problems)


def test_the_reason_holds() -> None:
    assert REASON_DECISIONS[PolicyReason.REPLY_RECIPIENT_LIMIT].value == "HOLD"


# ---- Dispatch ----------------------------------------------------------------------------------------------------


def test_a_new_recipient_beyond_the_limit_is_held_without_any_write(db: Database) -> None:
    first, second = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    transport = FakeEmailTransport()
    assert send(dispatcher(db, transport, limits=limits(1)), first).outcome is DispatchOutcome.ACCEPTED
    before = snapshot(db)
    blocked_untouched(db, second, send(dispatcher(db, transport, limits=limits(1)), second))
    assert snapshot(db) == before and len(transport.calls) == 1


def test_a_recipient_already_answered_today_does_not_count_again(db: Database) -> None:
    first = approved_reply(db, "p-1")
    assert send(dispatcher(db, limits=limits(1)), first).outcome is DispatchOutcome.ACCEPTED
    again = approved_reply(db, "p-2")  # the same customer writes again and is answered again
    assert send(dispatcher(db, limits=limits(1)), again, "corr-again").outcome is DispatchOutcome.ACCEPTED


def test_exhaustion_holds_only_new_recipients(db: Database) -> None:
    a, b, c = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B), approved_reply(db, "p-3", sender=C)
    assert send(dispatcher(db, limits=limits(2)), a).outcome is DispatchOutcome.ACCEPTED
    assert send(dispatcher(db, limits=limits(2)), b).outcome is DispatchOutcome.ACCEPTED
    blocked_untouched(db, c, send(dispatcher(db, limits=limits(2)), c))
    a2 = approved_reply(db, "p-4")
    assert send(dispatcher(db, limits=limits(2)), a2, "corr-a2").outcome is DispatchOutcome.ACCEPTED


def test_zero_holds_every_reply(db: Database) -> None:
    outbound_id = approved_reply(db)
    blocked_untouched(db, outbound_id, send(dispatcher(db, limits=limits(0)), outbound_id))


def test_a_held_reply_is_sent_on_the_next_local_day(db: Database) -> None:
    first, second = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    assert send(dispatcher(db, limits=limits(1)), first).outcome is DispatchOutcome.ACCEPTED
    blocked_untouched(db, second, send(dispatcher(db, limits=limits(1)), second))
    result = send(dispatcher(db, limits=limits(1), clock=FrozenClock(NOW + timedelta(days=1))), second, "corr-next-day")
    assert result.outcome is DispatchOutcome.ACCEPTED


@pytest.mark.parametrize("behavior", [FakeBehavior.TIMEOUT, FakeBehavior.UNKNOWN_RESULT, FakeBehavior.REJECT,
                                      FakeBehavior.FAIL_BEFORE_SUBMIT])
def test_every_attempt_claimed_today_counts_whatever_its_outcome(db: Database, behavior: FakeBehavior) -> None:
    first, second = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    send(dispatcher(db, FakeEmailTransport().script(behavior), limits=limits(1)), first)
    assert state(db, first).attempts  # an attempt was claimed (unknown, refused or not submitted)
    blocked_untouched(db, second, send(dispatcher(db, limits=limits(1)), second))


def test_a_retry_to_the_same_recipient_is_not_a_new_recipient(db: Database) -> None:
    outbound_id = approved_reply(db)
    send(dispatcher(db, FakeEmailTransport().script(FakeBehavior.FAIL_BEFORE_SUBMIT), limits=limits(1)), outbound_id)
    assert state(db, outbound_id).outbound.status is OutboundStatus.FAILED
    assert send(dispatcher(db, limits=limits(1)), outbound_id, "corr-retry").outcome is DispatchOutcome.ACCEPTED


def test_the_reservation_and_attempt_keep_the_recipient(db: Database) -> None:
    outbound_id = approved_reply(db)
    send(dispatcher(db), outbound_id)
    current = state(db, outbound_id)
    [reservation], [attempt] = current.reservations, current.attempts
    assert reservation.recipient == attempt.recipient == SENDER


def test_the_count_uses_the_recorded_recipient_not_the_current_contact(db: Database) -> None:
    outbound_id = approved_reply(db)
    send(dispatcher(db), outbound_id)
    contact_id = state(db, outbound_id).outbound.contact_id
    with db.transaction() as uow:
        contact = uow.contacts.get(contact_id)
        assert contact is not None
        changed = contact.model_copy(update={"identity": "renamed@prospect.example", "version": contact.version + 1})
        uow.contacts.update(changed, contact.version)
    with db.transaction() as uow:
        assert reply_recipients_today(uow, limits(5), NOW) == {SENDER}


@pytest.mark.parametrize("round_no", range(5))
def test_two_workers_cannot_both_take_the_last_slot(db_path: Path, round_no: int) -> None:
    with Database(db_path) as db:
        first, second = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    transport = FakeEmailTransport()
    results = run_concurrently(
        db_path,
        lambda db: send(dispatcher(db, transport, limits=limits(1)), first, "corr-a"),
        lambda db: send(dispatcher(db, transport, limits=limits(1)), second, "corr-b"),
    )
    assert all(isinstance(r, DispatchResult) for r in results), results
    outcomes = sorted(r.outcome.value for r in results if isinstance(r, DispatchResult))
    assert outcomes == sorted([DispatchOutcome.ACCEPTED.value, DispatchOutcome.BLOCKED.value])
    assert len(transport.calls) == 1
    [held] = [r for r in results if isinstance(r, DispatchResult) and r.outcome is DispatchOutcome.BLOCKED]
    assert held.reason_codes == (LIMIT,)


# ---- Counting ----------------------------------------------------------------------------------------------------


def a_real_attempt(db: Database) -> DispatchAttempt:
    outbound_id = approved_reply(db)
    send(dispatcher(db), outbound_id)
    [attempt] = state(db, outbound_id).attempts
    return attempt


def test_campaign_touches_and_website_replies_are_not_counted(db: Database) -> None:
    attempt = a_real_attempt(db)
    website = attempt.model_copy(update={"channel": Channel.WEBSITE})
    assert reply_recipients([(attempt, OutboundKind.FIRST_TOUCH), (attempt, OutboundKind.FOLLOW_UP), (website, OutboundKind.REPLY)],
                            [], date(2026, 6, 1)) == frozenset()
    assert reply_recipients([(attempt, OutboundKind.REPLY)], [], date(2026, 6, 1)) == {SENDER}


def reservation(recipient: str | None, *, day: date = date(2026, 6, 1), state_: QuotaReservationState = QuotaReservationState.ACTIVE,
                kind: OutboundKind = OutboundKind.REPLY) -> QuotaReservation:
    return QuotaReservation(reservation_id=f"qr-{abs(hash((recipient, day, state_, kind)))}", outbound_id="ob-1", kind=kind, policy_date=day,
                            timezone=COPENHAGEN, mailbox="sales@ourco.example", contact_id="ct-1", recipient=recipient,
                            state=state_, created_at=NOW, updated_at=NOW)


def test_only_todays_active_reply_reservations_count() -> None:
    today = date(2026, 6, 1)
    found = reply_recipients([], [
        reservation("a@x.example"),
        reservation("b@x.example", day=date(2026, 5, 31)),  # stale (an earlier day)
        reservation("c@x.example", state_=QuotaReservationState.RELEASED),
        reservation("d@x.example", state_=QuotaReservationState.CONSUMED),  # its attempt is what counts
        reservation("e@x.example", kind=OutboundKind.FIRST_TOUCH),
    ], today)
    assert found == {"a@x.example"}


def test_recipients_are_compared_case_and_space_insensitively() -> None:
    assert recipient_key("  Buyer@Prospect.Example ") == "buyer@prospect.example"
    taken = frozenset({"buyer@prospect.example"})
    assert evaluate_reply_recipient_limit(taken, " BUYER@prospect.example", 1) is None  # the same recipient
    check = evaluate_reply_recipient_limit(taken, "other@prospect.example", 1)
    assert check is not None and check.reason is PolicyReason.REPLY_RECIPIENT_LIMIT and check.detail == "reply recipients 1/1"
    assert evaluate_reply_recipient_limit(taken, "other@prospect.example", 2) is None


class _Attempts:
    def __init__(self, attempts: list[DispatchAttempt]) -> None:
        self.attempts = attempts

    def list_claimed_between(self, start: datetime, end: datetime) -> list[DispatchAttempt]:
        return [a for a in self.attempts if start <= a.claimed_at < end]


class _Uow:
    """Just what ``reply_recipients_today`` reads, to place claims at exact local instants."""

    def __init__(self, *claims: tuple[str, datetime]) -> None:
        self.claims = claims

    def bind(self, template: DispatchAttempt) -> "_Uow":
        self.dispatch_attempts = _Attempts([template.model_copy(update={"recipient": r, "claimed_at": at, "attempt_id": f"da-{i}"})
                                            for i, (r, at) in enumerate(self.claims)])
        self.outbound = type("O", (), {"get": staticmethod(lambda _id: type("M", (), {"kind": OutboundKind.REPLY, "idempotency_key": "reply:x"})())})()
        self.quota_reservations = type("R", (), {"list_active_for_date": staticmethod(lambda _d: [])})()
        return self


def local(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(COPENHAGEN))


def test_the_day_ends_at_local_midnight(db: Database) -> None:
    uow = _Uow(("late@x.example", local("2026-06-01T23:59:59")), ("early@x.example", local("2026-06-02T00:00:00"))).bind(a_real_attempt(db))
    tz = limits(5, timezone=COPENHAGEN)
    assert reply_recipients_today(uow, tz, local("2026-06-01T12:00")) == {"late@x.example"}  # type: ignore[arg-type]
    assert reply_recipients_today(uow, tz, local("2026-06-02T00:00:01")) == {"early@x.example"}  # type: ignore[arg-type]


@pytest.mark.parametrize(("day", "first", "last"), [
    ("2026-03-29", "2026-03-28T23:00:00+00:00", "2026-03-29T21:59:59+00:00"),  # spring forward: a 23-hour day
    ("2026-10-25", "2026-10-24T22:00:00+00:00", "2026-10-25T22:59:59+00:00"),  # fall back: a 25-hour day
])
def test_daylight_saving_days_are_whole_local_days(db: Database, day: str, first: str, last: str) -> None:
    start, end = datetime.fromisoformat(first), datetime.fromisoformat(last)
    uow = _Uow(("before@x.example", start - timedelta(seconds=1)), ("first@x.example", start), ("last@x.example", end),
               ("after@x.example", end + timedelta(seconds=1))).bind(a_real_attempt(db))
    found = reply_recipients_today(uow, limits(5, timezone=COPENHAGEN), local(f"{day}T12:00"))  # type: ignore[arg-type]
    assert found == {"first@x.example", "last@x.example"}


def test_the_repository_selects_attempts_by_claim_time(db: Database) -> None:
    attempt = a_real_attempt(db)
    with db.transaction() as uow:
        assert uow.dispatch_attempts.list_claimed_between(attempt.claimed_at, attempt.claimed_at + timedelta(microseconds=1)) == [attempt]
        assert uow.dispatch_attempts.list_claimed_between(attempt.claimed_at - timedelta(hours=1), attempt.claimed_at) == []
    assert attempt.claimed_at.astimezone(UTC) == NOW


# ---- Final verification ------------------------------------------------------------------------------------------

BOX2 = "help@ourco.example"


def legacy_reservation(db: Database, outbound_id: str) -> None:
    """An ACTIVE reply reservation for today as made before Stage 22e: no recipient recorded."""
    current = state(db, outbound_id).outbound
    with db.transaction() as uow:
        uow.quota_reservations.add(QuotaReservation(
            reservation_id="qr-legacy", outbound_id=outbound_id, kind=OutboundKind.REPLY, policy_date=local_date(NOW, policy.TZ),
            timezone=policy.TZ, mailbox=MAILBOX, contact_id=current.contact_id, created_at=NOW, updated_at=NOW))


def test_a_legacy_active_reservation_without_a_recipient_takes_a_slot_of_its_own(db: Database) -> None:
    legacy, other = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    legacy_reservation(db, legacy)
    with db.transaction() as uow:
        assert reply_recipients_today(uow, limits(5), NOW) == {"reservation:qr-legacy"}
    blocked_untouched(db, other, send(dispatcher(db, limits=limits(1)), other))
    assert send(dispatcher(db, limits=limits(2)), other, "corr-two").outcome is DispatchOutcome.ACCEPTED


def test_legacy_reservations_never_merge_with_each_other_or_with_an_address() -> None:
    legacy = [reservation(None).model_copy(update={"reservation_id": f"qr-old-{i}"}) for i in range(2)]
    found = reply_recipients([], [*legacy, reservation("a@x.example")], date(2026, 6, 1))
    assert found == {"reservation:qr-old-0", "reservation:qr-old-1", "a@x.example"}
    assert evaluate_reply_recipient_limit(found, "a@x.example", 3) is None
    assert evaluate_reply_recipient_limit(found, "new@x.example", 3) is not None


def two_threads_to_the_same_customer(db: Database) -> tuple[str, str]:
    first = approved_reply(db, "p-1")
    second = approved_reply(db, "p-2", subject="Another question")
    assert state(db, first).outbound.thread_id != state(db, second).outbound.thread_id
    return first, second


@pytest.mark.parametrize("round_no", range(5))
def test_concurrent_replies_to_the_same_recipient_take_one_slot(db_path: Path, round_no: int) -> None:
    with Database(db_path) as db:
        first, second = two_threads_to_the_same_customer(db)
        third = approved_reply(db, "p-3", sender=B)
    transport = FakeEmailTransport()
    results = run_concurrently(
        db_path,
        lambda db: send(dispatcher(db, transport, limits=limits(1)), first, "corr-a"),
        lambda db: send(dispatcher(db, transport, limits=limits(1)), second, "corr-b"),
    )
    assert [r.outcome for r in results if isinstance(r, DispatchResult)] == [DispatchOutcome.ACCEPTED] * 2, results
    assert len(transport.calls) == 2
    with Database(db_path) as db:
        with db.transaction() as uow:
            assert reply_recipients_today(uow, limits(1), NOW) == {SENDER}
        blocked_untouched(db, third, send(dispatcher(db, transport, limits=limits(1)), third))


@pytest.mark.parametrize("first_box", [MAILBOX, BOX2])
def test_the_limit_spans_every_mailbox(db: Database, first_box: str) -> None:
    second_box = BOX2 if first_box == MAILBOX else MAILBOX
    first = approved_reply(db, "p-1", mailbox=first_box, to_addresses=(first_box,))
    second = approved_reply(db, "p-2", sender=B, mailbox=second_box, to_addresses=(second_box,))
    boxes = (MAILBOX, BOX2)
    assert send(dispatcher(db, limits=limits(1), sender_mailboxes=boxes), first).outcome is DispatchOutcome.ACCEPTED
    assert state(db, first).attempts[0].sender_mailbox == first_box
    blocked_untouched(db, second, send(dispatcher(db, limits=limits(1), sender_mailboxes=boxes), second))
    assert send(dispatcher(db, limits=limits(2), sender_mailboxes=boxes), second, "corr-two").outcome is DispatchOutcome.ACCEPTED
    assert state(db, second).attempts[0].sender_mailbox == second_box


def test_a_repeat_recipient_is_still_bound_by_the_total_send_limit(db: Database) -> None:
    first, second = two_threads_to_the_same_customer(db)
    assert send(dispatcher(db, limits=limits(100, global_limits=GlobalDailyLimits(
        max_sends_per_day=1, max_new_contacts_per_day=10, max_follow_ups_per_day=10))), first).outcome is DispatchOutcome.ACCEPTED
    result = send(dispatcher(db, limits=limits(100, global_limits=GlobalDailyLimits(
        max_sends_per_day=1, max_new_contacts_per_day=10, max_follow_ups_per_day=10))), second, "corr-2")
    assert (result.outcome, result.reason_codes) == (DispatchOutcome.BLOCKED, (PolicyReason.GLOBAL_DAILY_LIMIT.value,))


def test_both_limits_are_reported_when_both_are_reached(db: Database) -> None:
    first, second = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    one = limits(1, global_limits=GlobalDailyLimits(max_sends_per_day=1, max_new_contacts_per_day=10, max_follow_ups_per_day=10))
    send(dispatcher(db, limits=one), first)
    result = send(dispatcher(db, limits=one), second)
    assert result.outcome is DispatchOutcome.BLOCKED
    assert set(result.reason_codes) == {PolicyReason.GLOBAL_DAILY_LIMIT.value, LIMIT}


def test_a_mailbox_send_limit_still_applies(db: Database) -> None:
    first, second = approved_reply(db, "p-1"), approved_reply(db, "p-2", sender=B)
    boxed = limits(100, mailboxes=(MailboxLimits(mailbox=MAILBOX, limits=ScopedDailyLimits(max_sends_per_day=1)),))
    send(dispatcher(db, limits=boxed), first)
    result = send(dispatcher(db, limits=boxed), second)
    assert (result.outcome, result.reason_codes) == (DispatchOutcome.BLOCKED, (PolicyReason.MAILBOX_DAILY_LIMIT.value,))


@pytest.mark.parametrize(("overrides", "code"), [
    ({"kill_switch": KillSwitchState(enabled=True, reason="stop", changed_at=NOW, changed_by="ops")}, PolicyReason.KILL_SWITCH),
    ({"clock": FrozenClock(NOW + timedelta(hours=6))}, PolicyReason.OUTSIDE_SENDING_WINDOW),  # 21:00 in Kyiv
])
def test_safety_gates_still_hold_with_recipient_slots_free(db: Database, overrides: dict[str, object], code: PolicyReason) -> None:
    outbound_id = approved_reply(db)
    transport = FakeEmailTransport()
    before = snapshot(db)
    result = send(dispatcher(db, transport, limits=limits(100), **overrides), outbound_id)  # type: ignore[arg-type]
    assert (result.outcome, result.reason_codes) == (DispatchOutcome.BLOCKED, (code.value,))
    assert snapshot(db) == before and transport.calls == []


def test_a_suppressed_recipient_is_never_answered_whatever_the_recipient_count(db: Database) -> None:
    outbound_id = approved_reply(db)
    with db.transaction() as uow:
        uow.dnc.add(DoNotContactEntry(entry_id="dnc-1", scope=DNCScope.EMAIL, value=SENDER, reason=DNCReason.OPERATOR,
                                      source_ref=EntityRef(kind=RefKind.OPERATOR_COMMAND, id="c"), created_by="op", created_at=NOW))
    result = send(dispatcher(db, limits=limits(100)), outbound_id)
    assert result.outcome is DispatchOutcome.BLOCKED and PolicyReason.DNC_EMAIL.value in result.reason_codes
    assert state(db, outbound_id).attempts == []
