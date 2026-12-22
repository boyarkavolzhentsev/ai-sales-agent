"""Stage 22b.1: conversation follow-ups in the customer's established language (English, Ukrainian, Russian, Danish),
end to end in PRODUCTION mode over fakes. The language comes only from the customer's own latest message, as Stage 6's
language gate established it (CUSTOMER_LANGUAGE_ASSESSED), with its provenance recorded on the draft. A missing (legacy),
failed, unsupported, unconfigured or conflicting language escalates LANGUAGE_UNCERTAIN once, and nothing is drafted.
Approval, dispatch, scheduling, quotas and cold outreach are unchanged."""

import sqlite3
from datetime import timedelta
from email import message_from_bytes, policy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.conversation import FollowUpExecutor
from app.conversation.drafts import FALLBACK_SUBJECTS, FOLLOW_UP_BODIES, check_follow_up, compose_follow_up
from app.conversation.language import established_language
from app.core.enums import EmailDirection, EscalationReason, LeadStatus, OutboundStatus, RefKind
from app.inbound.records import ref
from app.llm import CUSTOMER_LANGUAGE_CHECK, customer_language_problem, reply_language_problem
from app.llm.claim_check import draft_hash
from app.llm.composer import CLOSING_LINES
from app.persistence import FrozenClock
from app.policy.recipients import reply_recipients_today
from tests.dispatch.builders import send
from tests.primeclean.builders import LANGUAGES, PC_NOW, SENDER, PrimeClean, deployment
from tests.telegram.fakes import ALICE_CHAT

SUBJECTS = {"en": "Office cleaning price", "uk": "Ціна прибирання офісу", "ru": "Цена уборки офиса", "da": "Pris på kontorrengøring"}
APPROVED_BODIES = {
    "en": "Hello,\n\nI wanted to follow up on my previous message. If you have any questions, I would be glad to help.",
    "uk": "Добрий день!\n\nХочу нагадати про свій попередній лист. Якщо у вас є запитання, я з радістю допоможу.",
    "ru": "Здравствуйте!\n\nХочу напомнить о своём предыдущем письме. Если у вас есть вопросы, я с радостью помогу.",
    "da": "Hej,\n\nJeg vil gerne følge op på min tidligere besked. Hvis du har spørgsmål, hjælper jeg gerne.",
}
FIRST_DUE = PC_NOW + timedelta(days=3, hours=1)  # Thursday, inside the send window
SECOND_DUE = FIRST_DUE + timedelta(days=4, hours=1)  # Monday


@pytest.fixture
def pc(tmp_path: Path) -> PrimeClean:
    return deployment(tmp_path)


def approved_text(language: str) -> str:
    return f"{APPROVED_BODIES[language]}\n\n{CLOSING_LINES[language]}\n{SENDER.sender_name}\n{SENDER.company_name}"


# ---- The templates -------------------------------------------------------------------------------------------------


def test_the_templates_are_exactly_the_approved_ones_and_english_is_unchanged() -> None:
    assert FOLLOW_UP_BODIES == APPROVED_BODIES
    # The English body byte for byte as in Stage 9 (the subject now keeps the original capitalization).
    assert compose_follow_up("Re: Pricing question", SENDER, "en") == (
        "Re: Pricing question",
        "Hello,\n\nI wanted to follow up on my previous message. If you have any questions, I would be glad to help.\n\n"
        f"Best regards,\n{SENDER.sender_name}\n{SENDER.company_name}")


@pytest.mark.parametrize("language", LANGUAGES)
def test_each_template_is_in_its_own_language_and_only_in_it(language: str) -> None:
    _, body = compose_follow_up("Re: x", SENDER, language)
    assert body == approved_text(language)
    assert reply_language_problem(body, language) is None and customer_language_problem(body, language) is None
    assert [other for other in LANGUAGES if customer_language_problem(body, other) is None] == [language]
    assert check_follow_up("Re: x", body, SENDER).passed  # no claims in any language


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_message_without_a_subject_gets_the_fallback_subject_of_its_language(language: str) -> None:
    subject, _ = compose_follow_up(" ", SENDER, language)
    assert subject == FALLBACK_SUBJECTS[language]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(("previous", "expected"), [
    ("{s}", "Re: {s}"),              # the original capitalization, made a reply
    ("Re: {s}", "Re: {s}"),          # already a reply: never doubled
    ("RE: {s}", "RE: {s}"),          # any case of the prefix
    ("re:  {s} ", "re: {s}"),        # whitespace runs become one space, nothing else changes
])
def test_the_subject_keeps_its_capitalization_and_never_doubles_re(language: str, previous: str, expected: str) -> None:
    original = SUBJECTS[language]
    subject, _ = compose_follow_up(previous.format(s=original), SENDER, language)
    assert subject == expected.format(s=original)
    assert subject.casefold().count("re:") == 1


def test_a_language_without_a_template_is_never_written() -> None:
    with pytest.raises(ValueError):
        compose_follow_up("x", SENDER, "de")


# ---- End to end ----------------------------------------------------------------------------------------------------


def approve_newest(pc: PrimeClean) -> None:
    pc.c.sync()
    pc.c.telegram.press(ALICE_CHAT, pc.c.telegram.buttons_for(ALICE_CHAT, "Approve")[-1])
    assert pc.c.sync().outcomes == {"ACTION": 1}


def replied(pc: PrimeClean, language: str, sender: str | None = None) -> Any:
    """A customer message in ``language`` answered, approved and accepted by Gmail."""
    result = pc.ask("price", language, subject=SUBJECTS[language])
    assert result["final"]["reply_decision"] == "DRAFT_FOR_REVIEW", result["final"]
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    return result


def follow_ups(pc: PrimeClean, lead_id: str) -> list[Any]:
    with pc.c.db.transaction() as uow:
        return sorted((m for m in uow.outbound.list_by_lead(lead_id) if m.idempotency_key.startswith("follow-up:")),
                      key=lambda m: m.sequence_no)


def tick(pc: PrimeClean, at: Any) -> Any:
    pc.c.world.clock.set(at)
    return pc.c.app.follow_up_tick()


def draft_event(pc: PrimeClean, outbound_id: str) -> dict[str, Any]:
    with pc.c.db.transaction() as uow:
        [event] = [e.after for e in uow.audit.list_for_subject(ref(RefKind.OUTBOUND_MESSAGE, outbound_id)) if e.event_type == "DRAFT_CREATED"]
    assert event is not None
    return event


def assessment(pc: PrimeClean, message_id: str) -> Any:
    with pc.c.db.transaction() as uow:
        [event] = [e for e in uow.audit.list_for_subject(ref(RefKind.EMAIL_MESSAGE, message_id)) if e.event_type == "CUSTOMER_LANGUAGE_ASSESSED"]
    return event


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_follow_up_is_written_in_the_customers_language_and_sent_unchanged(pc: PrimeClean, language: str) -> None:
    result = replied(pc, language)
    lead_id, trigger = result["draft"].lead_id, result["message_id"]
    assert tick(pc, FIRST_DUE).drafted == 1
    [draft] = follow_ups(pc, lead_id)
    assert draft.body_final == approved_text(language)
    assert draft.subject == result["draft"].subject == f"Re: {SUBJECTS[language]}"  # the reply's subject, as written
    assert draft.content_hash == draft_hash(draft.subject, draft.body_final)
    # Provenance: the customer's own message and the gate decision that established its language.
    recorded = assessment(pc, trigger)
    assert recorded.after == {"message_id": trigger, "detected_language": language, "established": True, "problem": None,
                              "check": CUSTOMER_LANGUAGE_CHECK}
    assert draft_event(pc, draft.outbound_id)["language"] == {
        "source": "CUSTOMER_MESSAGE", "message_id": trigger, "assessment_event_id": recorded.event_id,
        "detected_language": language, "check": CUSTOMER_LANGUAGE_CHECK, "language": language}
    # Card, approval and Gmail carry exactly the stored text, into the customer's thread.
    pc.c.sync()
    [card] = [s for s in pc.c.telegram.sent if s.chat_id == ALICE_CHAT and draft.body_final in s.text]
    assert f"subject: {draft.subject}\n{draft.body_final}" in card.text
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    raw, gmail_thread = pc.c.gmail.sent_calls[-1]
    sent = message_from_bytes(raw, policy=policy.default)
    body = sent.get_content().replace("\r\n", "\n").removesuffix("\n")
    assert (str(sent["Subject"]), body) == (draft.subject, draft.body_final)
    assert draft_hash(str(sent["Subject"]), body) == draft.content_hash
    assert gmail_thread == pc.c.gmail.sent_calls[0][1]  # the same Gmail thread as the reply
    reply = message_from_bytes(pc.c.gmail.sent_calls[0][0], policy=policy.default)
    customer_id = str(reply["In-Reply-To"])
    assert customer_id and customer_id in str(sent["References"])  # still threaded on the customer's message
    with pc.c.db.transaction() as uow:
        after = uow.outbound.get(draft.outbound_id)
        [attempt] = uow.dispatch_attempts.list_for_outbound(draft.outbound_id)
    assert after is not None and after.status is OutboundStatus.SENT
    assert attempt.content_hash == attempt.permit.content_hash == draft.content_hash


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_customer_subject_that_already_is_a_reply_is_never_doubled(pc: PrimeClean, language: str) -> None:
    customer = f"Re: {SUBJECTS[language]}"
    result = pc.ask("price", language, subject=customer)
    assert result["draft"].subject == customer
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    assert tick(pc, FIRST_DUE).drafted == 1
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    assert tick(pc, SECOND_DUE).drafted == 1
    first, second = follow_ups(pc, result["draft"].lead_id)
    assert first.subject == second.subject == customer  # one subject for the whole conversation
    sent = [str(message_from_bytes(raw, policy=policy.default)["Subject"]) for raw, _ in pc.c.gmail.sent_calls]
    assert sent == [customer, customer]
    assert len({thread for _, thread in pc.c.gmail.sent_calls}) == 1


@pytest.mark.parametrize("language", ["uk", "ru", "da"])
def test_a_repeated_follow_up_keeps_the_established_language(pc: PrimeClean, language: str) -> None:
    result = replied(pc, language)
    assert tick(pc, FIRST_DUE).drafted == 1
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    assert tick(pc, SECOND_DUE).drafted == 1
    first, second = follow_ups(pc, result["draft"].lead_id)
    assert second.body_final == first.body_final == approved_text(language)
    provenance = draft_event(pc, second.outbound_id)["language"]
    assert provenance["message_id"] == result["message_id"] and provenance["language"] == language
    assert provenance["previous_follow_up_outbound_id"] == first.outbound_id


def test_one_follow_up_draft_however_often_the_worker_runs(pc: PrimeClean) -> None:
    result = replied(pc, "uk")
    assert tick(pc, FIRST_DUE).drafted == 1
    for _ in range(3):
        again = tick(pc, FIRST_DUE + timedelta(minutes=10))
        assert (again.drafted, again.claimed) == (0, 0)
    assert len(follow_ups(pc, result["draft"].lead_id)) == 1


# ---- LANGUAGE_UNCERTAIN ------------------------------------------------------------------------------------------


def forget_assessments(pc: PrimeClean) -> None:
    """A database from before Stage 22b.1: its messages have no CUSTOMER_LANGUAGE_ASSESSED record."""
    with sqlite3.connect(pc.c.db.path) as raw:
        for table in ("audit_events", "audit_event_subjects"):
            raw.execute(f"DROP TRIGGER {table}_no_delete")
        ids = [r[0] for r in raw.execute("SELECT event_id FROM audit_events WHERE event_type = 'CUSTOMER_LANGUAGE_ASSESSED'")]
        assert ids
        raw.executemany("DELETE FROM audit_event_subjects WHERE event_id = ?", [(i,) for i in ids])
        raw.executemany("DELETE FROM audit_events WHERE event_id = ?", [(i,) for i in ids])
        for table in ("audit_events", "audit_event_subjects"):
            raw.execute(f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


def language_escalations(pc: PrimeClean, lead_id: str) -> list[Any]:
    with pc.c.db.transaction() as uow:
        return [e for e in uow.escalations.list_by_lead(lead_id) if EscalationReason.LANGUAGE_UNCERTAIN in e.reasons]


def escalated_once(pc: PrimeClean, lead_id: str, problem: str) -> Any:
    [escalation] = language_escalations(pc, lead_id)
    assert escalation.trigger_ref.kind is RefKind.FOLLOW_UP_JOB
    with pc.c.db.transaction() as uow:
        [created] = [e.after for e in uow.audit.list_for_subject(ref(RefKind.ESCALATION, escalation.escalation_id))
                     if e.event_type == "ESCALATION_CREATED"]
        job = uow.follow_up_jobs.get(escalation.trigger_ref.id)
        lead = uow.leads.get(lead_id)
    assert created is not None and created["detail"] == problem
    assert job is not None and job.status.value == "BLOCKED" and job.block_codes == ("LANGUAGE_UNCERTAIN",)
    assert lead is not None and lead.status is LeadStatus.ON_HOLD
    assert follow_ups(pc, lead_id) == []  # nothing drafted
    return escalation


def test_a_legacy_message_without_an_assessment_is_never_guessed(pc: PrimeClean) -> None:
    result = replied(pc, "uk")
    forget_assessments(pc)
    outcome = tick(pc, FIRST_DUE)
    assert (outcome.claimed, outcome.drafted, outcome.blocked) == (1, 0, 1)
    escalated_once(pc, result["draft"].lead_id, "NOT_ESTABLISHED")


def test_a_language_no_longer_configured_goes_to_an_operator(pc: PrimeClean) -> None:
    result = replied(pc, "da")
    clock = FrozenClock(FIRST_DUE)
    services = pc.c.app.services
    narrowed = FollowUpExecutor(pc.c.db, clock, services.follow_up_executor._config.model_copy(  # noqa: SLF001
        update={"conversation_languages": ("en",)}))
    pc.c.world.clock.set(FIRST_DUE)
    services.follow_up_scheduler.schedule(next(iter(conversation_ids(pc))), correlation_id="c-s")
    [claim] = services.follow_up_scheduler.claim_due("w", correlation_id="c-c")
    assert narrowed.execute(claim, correlation_id="c-e").reason_codes == ("LANGUAGE_UNCERTAIN",)
    escalated_once(pc, result["draft"].lead_id, "NOT_CONFIGURED:da")


def conversation_ids(pc: PrimeClean) -> list[str]:
    with pc.c.db.transaction() as uow:
        return [c.conversation_id for c in uow.conversations.list_waiting_on_email(10)]


def test_the_escalation_is_created_once_across_retries_and_workers(pc: PrimeClean) -> None:
    result = replied(pc, "ru")
    forget_assessments(pc)
    tick(pc, FIRST_DUE)
    for minutes in (5, 30, 120):  # later worker passes: nothing new is scheduled, claimed or escalated
        again = tick(pc, FIRST_DUE + timedelta(minutes=minutes))
        assert (again.scheduled, again.claimed, again.blocked) == (0, 0, 0)
    escalation = escalated_once(pc, result["draft"].lead_id, "NOT_ESTABLISHED")
    with pc.c.db.transaction() as uow:
        created = [e for e in uow.audit.list_for_subject(ref(RefKind.ESCALATION, escalation.escalation_id)) if e.event_type == "ESCALATION_CREATED"]
    assert len(created) == 1


def test_a_replayed_execution_of_the_same_claim_adds_nothing(pc: PrimeClean) -> None:
    result = replied(pc, "uk")
    forget_assessments(pc)
    services = pc.c.app.services
    pc.c.world.clock.set(FIRST_DUE)
    services.follow_up_scheduler.schedule(conversation_ids(pc)[0], correlation_id="c-s")
    [claim] = services.follow_up_scheduler.claim_due("w", correlation_id="c-c")
    assert services.follow_up_executor.execute(claim, correlation_id="c-e").outcome.value == "BLOCKED"
    assert services.follow_up_executor.execute(claim, correlation_id="c-e2").outcome.value == "STALE_CLAIM"
    escalated_once(pc, result["draft"].lead_id, "NOT_ESTABLISHED")


def test_escalating_the_same_job_again_adds_no_second_escalation(pc: PrimeClean) -> None:
    """Defence in depth below the claim-token check: the escalation id is stable per job and added once."""
    result = replied(pc, "uk")
    forget_assessments(pc)
    tick(pc, FIRST_DUE)
    escalation = escalated_once(pc, result["draft"].lead_id, "NOT_ESTABLISHED")
    with pc.c.db.transaction() as uow:
        job = uow.follow_up_jobs.get(escalation.trigger_ref.id)
        assert job is not None
        conversation = uow.conversations.get(job.conversation_id)
        assert conversation is not None
        lead = uow.leads.get(result["draft"].lead_id)
        decision = established_language(uow, conversation, None, ALL)
        FollowUpExecutor._escalate_language(uow, job, conversation, lead, decision, "c-again", FIRST_DUE)  # noqa: SLF001
    escalated_once(pc, result["draft"].lead_id, "NOT_ESTABLISHED")
    with pc.c.db.transaction() as uow:
        created = [e for e in uow.audit.list_for_subject(ref(RefKind.ESCALATION, escalation.escalation_id)) if e.event_type == "ESCALATION_CREATED"]
    assert len(created) == 1


def test_the_operator_sees_the_follow_up_escalation_in_telegram(pc: PrimeClean) -> None:
    replied(pc, "uk")
    forget_assessments(pc)
    tick(pc, FIRST_DUE)
    pc.c.sync()
    [card] = [s for s in pc.c.telegram.sent if s.chat_id == ALICE_CHAT and s.text.startswith("Escalation to review")]
    assert "LANGUAGE_UNCERTAIN" in card.text


# ---- The resolver's rules, on recorded facts -----------------------------------------------------------------------


class Facts:
    """A read-only stand-in for the two repositories the resolver reads."""

    def __init__(self, direction: EmailDirection = EmailDirection.INBOUND, assessed: dict[str, Any] | None = None,
                 anchor_language: str | None = None) -> None:
        self.messages = SimpleNamespace(get=lambda _id: SimpleNamespace(direction=direction))
        events: dict[tuple[RefKind, str], list[Any]] = {}
        if assessed is not None:
            events[(RefKind.EMAIL_MESSAGE, "m-1")] = [SimpleNamespace(event_type="CUSTOMER_LANGUAGE_ASSESSED", event_id="ae-1", after=assessed)]
        if anchor_language is not None:
            events[(RefKind.OUTBOUND_MESSAGE, "ob-1")] = [SimpleNamespace(event_type="DRAFT_CREATED", event_id="ae-2",
                                                                          after={"language": {"language": anchor_language}})]
        self.audit = SimpleNamespace(list_for_subject=lambda r: events.get((r.kind, r.id), []))


def assessed(language: str = "uk", established: bool = True, problem: str | None = None) -> dict[str, Any]:
    return {"message_id": "m-1", "detected_language": language, "established": established, "problem": problem, "check": CUSTOMER_LANGUAGE_CHECK}


CONVERSATION = SimpleNamespace(last_inbound_message_id="m-1")
ANCHOR = SimpleNamespace(outbound_id="ob-1")
ALL = ("en", "uk", "ru", "da")


@pytest.mark.parametrize(("facts", "configured", "problem"), [
    (Facts(assessed=None), ALL, "NOT_ESTABLISHED"),  # legacy: never guessed
    (Facts(assessed=assessed(established=False, problem="CUSTOMER_TEXT:LANGUAGE_UNDETERMINED")), ALL,
     "CUSTOMER_TEXT_UNCERTAIN:CUSTOMER_TEXT:LANGUAGE_UNDETERMINED"),
    (Facts(assessed=assessed("de")), ALL + ("de",), "UNSUPPORTED_LANGUAGE:de"),  # configured, but no template
    (Facts(assessed=assessed("uk")), ("en", "da"), "NOT_CONFIGURED:uk"),
    (Facts(assessed=assessed("uk"), anchor_language="ru"), ALL, "CONFLICTING_LANGUAGE:ru:uk"),
    (Facts(direction=EmailDirection.OUTBOUND, assessed=assessed()), ALL, "NO_CUSTOMER_MESSAGE"),  # our own mail never establishes
])
def test_every_uncertain_language_is_reported_and_never_guessed(facts: Facts, configured: tuple[str, ...], problem: str) -> None:
    decision = established_language(facts, CONVERSATION, ANCHOR, configured)  # type: ignore[arg-type]
    assert (decision.language, decision.problem) == (None, problem)


def test_no_customer_message_at_all_is_uncertain() -> None:
    decision = established_language(Facts(assessed=assessed()), SimpleNamespace(last_inbound_message_id=None), None, ALL)  # type: ignore[arg-type]
    assert (decision.language, decision.problem) == (None, "NO_CUSTOMER_MESSAGE")


def test_a_region_tag_is_written_in_its_language_and_an_agreeing_previous_follow_up_is_kept() -> None:
    decision = established_language(Facts(assessed=assessed("uk-UA"), anchor_language="uk"), CONVERSATION, ANCHOR, ("en", "uk-UA"))  # type: ignore[arg-type]
    assert (decision.language, decision.problem) == ("uk", None)
    assert decision.provenance["previous_follow_up_outbound_id"] == "ob-1"


# ---- What is unchanged ---------------------------------------------------------------------------------------------


def recipients_on(pc: PrimeClean, at: Any) -> frozenset[str]:
    with pc.c.db.transaction() as uow:
        return reply_recipients_today(uow, pc.c.app.services.follow_up_executor._config.limits, at)  # noqa: SLF001


def test_a_follow_up_on_another_day_takes_no_unique_recipient_slot(pc: PrimeClean) -> None:
    replied(pc, "uk")  # Monday: the reply takes Monday's slot for this customer
    assert len(recipients_on(pc, PC_NOW)) == 1
    assert tick(pc, FIRST_DUE).drafted == 1  # Thursday
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    assert recipients_on(pc, FIRST_DUE) == frozenset()  # the follow-up took no Thursday slot
    assert len(recipients_on(pc, PC_NOW)) == 1  # and Monday is unchanged


def test_an_active_follow_up_reservation_takes_no_slot_but_a_reply_reservation_does() -> None:
    """An ACTIVE reservation (e.g. a follow-up whose outcome is UNKNOWN) counts only when it is for a reply."""
    from app.core.enums import OutboundKind
    from app.persistence.records import QuotaReservationState
    from app.policy.windows import local_date
    limits = deployment_limits()
    today = local_date(FIRST_DUE, limits.timezone)
    def reservation(outbound_id: str, recipient: str) -> Any:
        return SimpleNamespace(reservation_id=f"qr-{outbound_id}", outbound_id=outbound_id, kind=OutboundKind.REPLY,
                               state=QuotaReservationState.ACTIVE, policy_date=today, recipient=recipient)
    messages = {"ob-follow": SimpleNamespace(kind=OutboundKind.REPLY, idempotency_key="follow-up:fu-1"),
                "ob-reply": SimpleNamespace(kind=OutboundKind.REPLY, idempotency_key="reply:m-1")}
    uow = SimpleNamespace(
        dispatch_attempts=SimpleNamespace(list_claimed_between=lambda _a, _b: []),
        quota_reservations=SimpleNamespace(list_active_for_date=lambda _d: [reservation("ob-follow", "a@x.example"),
                                                                          reservation("ob-reply", "b@x.example")]),
        outbound=SimpleNamespace(get=messages.get),
    )
    assert reply_recipients_today(uow, limits, FIRST_DUE) == {"b@x.example"}  # type: ignore[arg-type]


def deployment_limits() -> Any:
    from tests.policy.builders import limits
    return limits(sends=10, new_contacts=10)


def test_a_follow_up_is_sent_when_the_days_unique_recipients_are_used_up(tmp_path: Path) -> None:
    """With a limit of 1 already used on Thursday by another customer's reply, the follow-up still goes out; a reply
    to a new customer is still held: the limit's scope is replies to customer messages, unchanged."""
    pc = deployment(tmp_path, MAX_REPLY_RECIPIENTS_PER_DAY="1")
    first = replied(pc, "uk")  # Monday
    pc.c.world.clock.set(FIRST_DUE)
    replied(pc, "en")  # Thursday: another customer answered, the day's only slot is used
    assert len(recipients_on(pc, FIRST_DUE)) == 1
    assert tick(pc, FIRST_DUE).drafted == 1
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1  # not held by REPLY_RECIPIENT_LIMIT
    [follow_up] = follow_ups(pc, first["draft"].lead_id)
    with pc.c.db.transaction() as uow:
        assert (sent := uow.outbound.get(follow_up.outbound_id)) is not None and sent.status is OutboundStatus.SENT
    assert len(recipients_on(pc, FIRST_DUE)) == 1
    third = pc.ask("price", "ru", subject=SUBJECTS["ru"])  # a reply to a new customer on the same day
    approve_newest(pc)
    result = send(pc.c.app.services.dispatch, third["draft"].outbound_id, "corr-third")
    assert (result.outcome.value, result.reason_codes) == ("BLOCKED", ("REPLY_RECIPIENT_LIMIT",))


def test_the_per_contact_follow_up_limit_still_bounds_localized_follow_ups(tmp_path: Path) -> None:
    pc = deployment(tmp_path, MAX_FOLLOW_UPS_PER_CONTACT="1")
    result = replied(pc, "da")
    assert tick(pc, FIRST_DUE).drafted == 1
    approve_newest(pc)
    assert pc.c.app.dispatch_tick().accepted == 1
    later = tick(pc, SECOND_DUE)
    assert (later.scheduled, later.drafted) == (0, 0)  # MAX_FOLLOW_UPS, exactly as before
    assert len(follow_ups(pc, result["draft"].lead_id)) == 1 and language_escalations(pc, result["draft"].lead_id) == []


def test_a_send_window_hold_defers_without_escalating_or_drafting(pc: PrimeClean) -> None:
    result = replied(pc, "uk")
    saturday = PC_NOW + timedelta(days=5, hours=1)  # due Thursday, first run on Saturday: outside the window
    outcome = tick(pc, saturday)
    assert (outcome.drafted, outcome.deferred) == (0, 1)
    assert follow_ups(pc, result["draft"].lead_id) == [] and language_escalations(pc, result["draft"].lead_id) == []


def test_cold_outreach_is_untouched() -> None:
    import app.campaign.composer as campaign
    source = Path(campaign.__file__).read_text(encoding="utf-8")
    assert "FOLLOW_UP_BODIES" not in source and "established_language" not in source
