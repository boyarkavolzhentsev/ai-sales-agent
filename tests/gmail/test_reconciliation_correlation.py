"""Stage 22a: Gmail replaces the Message-ID the application submits (observed live), so a sent
message is correlated by the attempt-specific ``X-Sales-Agent-Dispatch`` marker (or a surviving
Message-ID) AND validated for sender, recipient and exact content. Content alone, ambiguity,
mismatches and read errors never confirm delivery and never cause a resend. After acceptance
the Message-ID Gmail stored is recorded (best effort), next to the one that was submitted."""

from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from pathlib import Path

import pytest

from app.core.enums import OutboundStatus
from app.dispatch import DispatchRequest
from app.dispatch.transport import DISPATCH_HEADER, ReconciliationFinding, ReconciliationQuery, TransportOutcome
from app.integrations.gmail.errors import Delivery, GmailCode, GmailError
from app.integrations.gmail.reconciliation import GmailReconciler
from app.persistence import Database, DispatchAttemptState
from tests.campaign.builders import PROSPECT, campaign_messages
from tests.gmail.fakes import ACCOUNT, FakeGmailApi, Send, StoredMessage, customer_email
from tests.gmail.test_cross_stage import gmail_world
from tests.gmail.test_transport_and_reconciliation import CLAIMED, request, transport
from tests.orchestration.builders import approve_pending, enrolled

FOUND, NOT_FOUND, UNKNOWN = ReconciliationFinding.ACCEPTED, ReconciliationFinding.NOT_FOUND, ReconciliationFinding.UNKNOWN


def query(**overrides: object) -> ReconciliationQuery:
    req = request()
    data: dict[str, object] = {"request_id": req.request_id, "rfc_message_id": req.rfc_message_id, "sender_mailbox": req.sender_mailbox,
                               "recipient": req.recipient, "subject": req.subject, "body": req.body, "claimed_at": CLAIMED}
    return ReconciliationQuery.model_validate(data | overrides)


def lookup(api: FakeGmailApi, q: ReconciliationQuery | None = None):  # noqa: ANN201
    q = q or query()
    return GmailReconciler(api).lookup(q.request_id, q.rfc_message_id, query=q)


def lost(api: FakeGmailApi, **overrides: object) -> None:
    """Gmail stored the message but the response was lost (the attempt is UNKNOWN)."""
    api.send_script.append(Send.ACCEPT_THEN_LOSE_RESPONSE)
    assert transport(api).submit(request(**overrides)).outcome is TransportOutcome.UNKNOWN


def tamper(api: FakeGmailApi, gmail_id: str, edit) -> None:  # noqa: ANN001
    stored = api.messages[gmail_id]
    parsed = message_from_bytes(stored.raw, policy=policy.default)
    edit(parsed)
    api.messages[gmail_id] = StoredMessage(stored.message_id, stored.thread_id, stored.labels, stored.internal_ms, parsed.as_bytes())


def only_sent(api: FakeGmailApi) -> str:
    [gmail_id] = [m for m, s in api.messages.items() if "SENT" in s.labels]
    return gmail_id


# ---- Correlation ------------------------------------------------------------------------------------------------


def test_the_marker_confirms_delivery_although_gmail_rewrote_the_message_id() -> None:
    api = FakeGmailApi()
    lost(api)
    gmail_id = only_sent(api)
    stored = str(api.messages[gmail_id].headers["Message-ID"])
    assert stored != request().rfc_message_id  # the live observation, modelled
    result = lookup(api)
    assert (result.finding, result.reason_code, result.provider_message_id) == (FOUND, "GMAIL_SENT_MESSAGE_FOUND", gmail_id)
    assert result.provider_rfc_message_id == stored


def test_a_surviving_message_id_correlates_when_the_marker_is_gone() -> None:
    api = FakeGmailApi(rewrite_message_id=False, strip_headers=(DISPATCH_HEADER,))
    lost(api)
    assert lookup(api).finding is FOUND


def test_content_alone_never_confirms_delivery() -> None:
    api = FakeGmailApi(strip_headers=(DISPATCH_HEADER,))  # no marker, and Gmail's own Message-ID
    lost(api)
    result = lookup(api)
    assert (result.finding, result.reason_code) == (NOT_FOUND, "GMAIL_UNCORRELATED_CONTENT_MATCH")  # for an operator
    assert result.as_transport_result().outcome is TransportOutcome.UNKNOWN  # stays unresolved


def test_another_attempts_marker_is_never_this_attempts_proof() -> None:
    api = FakeGmailApi()
    lost(api, request_id="da_other", rfc_message_id="<da_other@ourco.example>")  # same text, another attempt
    result = lookup(api)
    assert result.finding is not FOUND and result.reason_code == "GMAIL_UNCORRELATED_CONTENT_MATCH"


def test_two_correlated_copies_are_ambiguous() -> None:
    api = FakeGmailApi()
    lost(api)
    lost(api)  # the same attempt id twice in Sent (should never happen; never guessed if it does)
    assert (lookup(api).finding, lookup(api).reason_code) == (UNKNOWN, "GMAIL_AMBIGUOUS_MATCH")


def test_conflicting_markers_are_never_trusted() -> None:
    api = FakeGmailApi()
    lost(api)
    tamper(api, only_sent(api), lambda m: m.__setitem__(DISPATCH_HEADER, "da_other"))
    assert (lookup(api).finding, lookup(api).reason_code) == (UNKNOWN, "GMAIL_CONFLICTING_DISPATCH_MARKERS")


# ---- Integrity of a correlated candidate -------------------------------------------------------------------------


def _replace(name: str, value: str):  # noqa: ANN202
    def edit(message) -> None:  # noqa: ANN001
        del message[name]
        message[name] = value
    return edit


@pytest.mark.parametrize(("edit", "code"), [
    (_replace("Subject", "Re: Something else"), "SUBJECT"),
    (_replace("To", "someone@else.example"), "RECIPIENT"),
    (lambda m: m.__setitem__("Cc", "extra@else.example"), "RECIPIENT"),
    (lambda m: m.__setitem__("Bcc", "hidden@else.example"), "RECIPIENT"),
    (_replace("From", "Imposter <other@ourco.example>"), "SENDER"),
    (lambda m: m.set_content("A different body."), "BODY"),
])
def test_a_correlated_message_that_differs_is_never_confirmed(edit, code: str) -> None:  # noqa: ANN001
    api = FakeGmailApi(rewrite_message_id=False)  # found by its Message-ID whatever was changed
    lost(api)
    tamper(api, only_sent(api), edit)
    result = lookup(api)
    assert (result.finding, result.reason_code) == (UNKNOWN, f"GMAIL_CORRELATED_MISMATCH:{code}")


def test_a_correlated_copy_outside_sent_is_never_confirmed() -> None:
    api = FakeGmailApi(rewrite_message_id=False)
    lost(api)
    gmail_id = only_sent(api)
    stored = api.messages[gmail_id]
    api.messages[gmail_id] = StoredMessage(gmail_id, stored.thread_id, ("INBOX",), stored.internal_ms, stored.raw)
    assert (lookup(api).finding, lookup(api).reason_code) == (UNKNOWN, "GMAIL_CORRELATED_MISMATCH:NOT_SENT")


# ---- Missing, late and failing ------------------------------------------------------------------------------------


def test_a_changed_recipient_is_not_even_a_candidate_without_a_surviving_message_id() -> None:
    api = FakeGmailApi()
    lost(api)
    tamper(api, only_sent(api), _replace("To", "someone@else.example"))
    assert lookup(api).finding is NOT_FOUND


def test_nothing_found_is_never_a_rejection_and_outside_the_window_is_not_found() -> None:
    api = FakeGmailApi()
    assert (lookup(api).finding, lookup(api).reason_code) == (NOT_FOUND, "GMAIL_NOT_FOUND")
    lost(api)
    far = lookup(api, query(claimed_at=CLAIMED + timedelta(days=2)))  # another day: not this attempt's window
    assert (far.finding, far.reason_code) == (NOT_FOUND, "GMAIL_NOT_FOUND")


@pytest.mark.parametrize("method", ["find_message_ids", "get_raw"])
def test_read_errors_keep_the_attempt_unresolved(method: str) -> None:
    api = FakeGmailApi()
    lost(api)
    api.fail[method] = GmailError(GmailCode.TEMPORARY_PROVIDER_ERROR, status=503, delivery=Delivery.UNKNOWN)
    assert lookup(api).finding is UNKNOWN


def test_without_the_attempts_query_nothing_is_confirmed() -> None:
    api = FakeGmailApi()
    lost(api)
    assert GmailReconciler(api).lookup("da_1", "<da_1@ourco.example>").reason_code == "GMAIL_RECONCILIATION_QUERY_MISSING"
    mismatched = query(request_id="da_2")
    assert GmailReconciler(api).lookup("da_1", "<da_1@ourco.example>", query=mismatched).finding is UNKNOWN


# ---- The transport after acceptance ---------------------------------------------------------------------------------


def test_the_submitted_email_carries_the_marker_and_the_stored_message_id_is_returned() -> None:
    api = FakeGmailApi()
    result = transport(api).submit(request())
    submitted = message_from_bytes(api.sent_calls[0][0], policy=policy.default)
    assert str(submitted[DISPATCH_HEADER]) == "da_1" and str(submitted["Message-ID"]) == "<da_1@ourco.example>"
    assert result.outcome is TransportOutcome.ACCEPTED
    assert result.provider_rfc_message_id == str(api.messages[result.provider_message_id].headers["Message-ID"])  # type: ignore[index]


def test_a_failed_message_id_read_never_downgrades_acceptance_or_resends() -> None:
    api = FakeGmailApi()
    api.fail["get_metadata"] = GmailError(GmailCode.TEMPORARY_PROVIDER_ERROR, status=503, delivery=Delivery.UNKNOWN)
    result = transport(api).submit(request())
    assert (result.outcome, result.provider_rfc_message_id) == (TransportOutcome.ACCEPTED, None)
    assert len(api.sent_calls) == 1


# ---- Through Stage 8 and the runtime ----------------------------------------------------------------------------------


def unknown_touch(tmp_path: Path, api: FakeGmailApi):  # noqa: ANN201
    api.send_script.append(Send.ACCEPT_THEN_LOSE_RESPONSE)
    w = gmail_world(tmp_path, api)
    enrolled(w)
    w.execute()
    approve_pending(w)
    assert w.execute(dispatch=True).subsystem_outcome == "UNKNOWN"
    [message] = campaign_messages(w.db, w.lead)
    return w, message.outbound_id


def attempts(w, outbound_id: str):  # noqa: ANN001, ANN201
    with w.db.transaction() as uow:
        return uow.dispatch_attempts.list_for_outbound(outbound_id)


def test_an_unknown_send_is_reconciled_by_its_marker_and_keeps_both_message_ids(tmp_path: Path) -> None:
    api = FakeGmailApi()
    w, outbound_id = unknown_touch(tmp_path, api)
    result = w.app.reconcile()
    assert (result.processed, result.accepted, result.unresolved) == (1, 1, 0)
    [attempt] = attempts(w, outbound_id)
    gmail_copy = api.messages[attempt.provider_message_id or ""]
    assert attempt.state is DispatchAttemptState.ACCEPTED
    assert attempt.rfc_message_id.endswith("@ourco.example>")  # what was submitted (history)
    assert attempt.provider_rfc_message_id == str(gmail_copy.headers["Message-ID"])  # what Gmail stored
    with w.db.transaction() as uow:
        outbound = uow.outbound.get(outbound_id)
        stored = uow.messages.get_by_rfc_message_id(attempt.provider_rfc_message_id)
    assert outbound is not None and outbound.status is OutboundStatus.SENT
    assert stored is not None and stored.direction.value == "OUTBOUND"  # replies thread by Gmail's id
    assert w.app.reconcile().processed == 0 and len(api.sent_calls) == 1  # nothing left, nothing resent
    w.app.stop()


def test_an_uncorrelated_or_missing_message_stays_unresolved_and_is_never_resent(tmp_path: Path) -> None:
    api = FakeGmailApi(strip_headers=(DISPATCH_HEADER,))  # Gmail kept the content, but no correlation survived
    w, outbound_id = unknown_touch(tmp_path, api)
    for _ in range(3):
        result = w.app.reconcile()
        assert (result.processed, result.accepted, result.unresolved) == (1, 0, 1)
    [attempt] = attempts(w, outbound_id)
    assert attempt.state is DispatchAttemptState.UNKNOWN and attempt.resolved_at is None
    review = w.app.services.dispatch.reconcile(DispatchRequest(outbound_id=outbound_id, correlation_id="review"))  # type: ignore[union-attr]
    assert "GMAIL_UNCORRELATED_CONTENT_MATCH" in review.reason_codes  # what an operator sees
    blocked = w.app.services.dispatch.dispatch(DispatchRequest(outbound_id=outbound_id, correlation_id="retry"))  # type: ignore[union-attr]
    assert "ATTEMPT_UNRESOLVED" in blocked.reason_codes
    assert w.app.dispatch_tick().processed == 0 and len(api.sent_calls) == 1  # never a second copy
    w.app.stop()


def test_an_accepted_send_whose_message_id_cannot_be_read_stays_sent(tmp_path: Path) -> None:
    api = FakeGmailApi()
    api.fail_once["get_metadata"] = [GmailError(GmailCode.TEMPORARY_PROVIDER_ERROR, status=503, delivery=Delivery.UNKNOWN)]
    w = gmail_world(tmp_path, api)
    enrolled(w)
    w.execute()
    approve_pending(w)
    assert w.execute(dispatch=True).subsystem_outcome == "ACCEPTED"
    [message] = campaign_messages(w.db, w.lead)
    [attempt] = attempts(w, message.outbound_id)
    assert (attempt.state, attempt.provider_rfc_message_id) == (DispatchAttemptState.ACCEPTED, None)
    with w.db.transaction() as uow:
        assert uow.messages.get_by_rfc_message_id(attempt.rfc_message_id) is not None  # falls back to the submitted id
    assert message.status is OutboundStatus.SENT and len(api.sent_calls) == 1
    w.app.stop()


def test_concurrent_reconciliation_resolves_once(tmp_path: Path) -> None:
    from tests.conversation.test_races_and_recovery import run_concurrently
    from tests.gmail.builders import gmail_runtime

    api = FakeGmailApi()
    w, outbound_id = unknown_touch(tmp_path, api)
    w.app.stop()

    def one_process(_db) -> object:  # noqa: ANN001 - its own runtime over the same database and Gmail
        app = gmail_runtime(tmp_path, api)
        app.start()
        try:
            return app.reconcile()
        finally:
            app.stop()

    results = run_concurrently(Path(w.db.path), one_process, one_process)
    assert not any(isinstance(r, BaseException) for r in results), results
    # The loser of the race either replays the recorded outcome or finds nothing left, so the
    # pass counters vary; the proof of "once" is the state: one transition, one acceptance event.
    assert {r.accepted for r in results} <= {0, 1} and sum(r.accepted for r in results) >= 1  # type: ignore[union-attr]
    with Database(w.db.path) as db, db.transaction() as uow:
        [attempt] = uow.dispatch_attempts.list_for_outbound(outbound_id)
        accepted_events = uow._tx.fetch_all(  # noqa: SLF001
            "SELECT COUNT(*) FROM audit_events WHERE event_type = 'DISPATCH_ACCEPTED'")[0][0]
    assert attempt.state is DispatchAttemptState.ACCEPTED and attempt.version == 3  # CLAIMED -> UNKNOWN -> ACCEPTED, once
    assert accepted_events == 1 and len(api.sent_calls) == 1


def test_claimed_at_is_timezone_aware_in_the_query() -> None:
    assert query().claimed_at.tzinfo is not None and CLAIMED < datetime(2026, 6, 1, 12, 0, 30, tzinfo=UTC)


# ---- Non-English and long text survive MIME encoding (no false mismatches) -------------------------------------------


@pytest.mark.parametrize(("subject", "body"), [
    ("Re: Прибирання холодильника", "Дякуємо за запитання.\n\nЗ повагою,\nPrimeClean\nPrimeClean ApS"),
    ("Re: Уборка холодильника", "Спасибо за вопрос.\n\nС уважением,\nPrimeClean\nPrimeClean ApS"),
    ("Re: Rengøring af køleskab", "Tak for dit spørgsmål.\n\nMed venlig hilsen,\nPrimeClean\nPrimeClean ApS"),
    ("Re: " + "A very long subject line about weekly office cleaning and refrigerator care " * 3,
     "Line one.\nLine two with a long tail " + "x" * 300 + "\n\nBest regards,\nPrimeClean\nPrimeClean ApS"),
])
def test_encoded_subjects_and_bodies_reconcile_exactly(subject: str, body: str) -> None:
    api = FakeGmailApi()
    lost(api, subject=subject, body=body)
    result = lookup(api, query(subject=subject, body=body))
    assert (result.finding, result.reason_code) == (FOUND, "GMAIL_SENT_MESSAGE_FOUND")
    changed = lookup(api, query(subject=subject, body=body + " "))  # one extra character is a mismatch
    assert (changed.finding, changed.reason_code) == (UNKNOWN, "GMAIL_CORRELATED_MISMATCH:BODY")


# ---- Incomplete searches fail closed ---------------------------------------------------------------------------------


def _other_sent(api: FakeGmailApi, count: int) -> None:
    """Other sent mail to the same recipient in the same window (e.g. a busy conversation)."""
    for n in range(count):
        api.send_script.append(Send.ACCEPT)
        transport(api).submit(request(request_id=f"da_x{n}", rfc_message_id=f"<da_x{n}@ourco.example>", body=f"Other message {n}."))


def test_a_full_candidate_list_is_judged_but_a_longer_one_fails_closed() -> None:
    from app.integrations.gmail.reconciliation import MAX_CANDIDATES

    api = FakeGmailApi()
    lost(api)
    _other_sent(api, MAX_CANDIDATES - 1)  # exactly MAX_CANDIDATES in the window: complete, judged
    assert lookup(api).finding is FOUND
    _other_sent(api, 1)  # one more: the list may be incomplete, so it is never judged
    result = lookup(api)
    assert (result.finding, result.reason_code) == (UNKNOWN, "GMAIL_CANDIDATES_TRUNCATED")


def test_a_truncated_message_id_search_also_fails_closed() -> None:
    from app.integrations.gmail.reconciliation import MAX_CANDIDATES

    api = FakeGmailApi(rewrite_message_id=False)
    for _ in range(MAX_CANDIDATES + 1):
        api.deliver(customer_email(message_id="<da_1@ourco.example>"))  # many copies of the submitted Message-ID
    assert lookup(api).reason_code == "GMAIL_CANDIDATES_TRUNCATED"


# ---- Replies: In-Reply-To and the customer's Gmail thread ------------------------------------------------------------

CUSTOMER_MSG = "<p-1@prospect.example>"


def lost_reply(api: FakeGmailApi) -> str:
    """The customer's message is in a thread; our reply was sent into it, the response lost."""
    customer = api.deliver(customer_email(message_id=CUSTOMER_MSG), thread_id="t-customer")
    lost(api, in_reply_to=CUSTOMER_MSG, references=(CUSTOMER_MSG,))
    assert api.messages[only_sent(api)].thread_id == "t-customer"
    return customer


def test_a_reply_is_confirmed_with_its_in_reply_to_and_the_customers_thread() -> None:
    api = FakeGmailApi()
    lost_reply(api)
    assert lookup(api, query(in_reply_to=CUSTOMER_MSG)).finding is FOUND


def test_a_reply_with_another_in_reply_to_is_never_confirmed() -> None:
    api = FakeGmailApi()
    lost_reply(api)
    tamper(api, only_sent(api), _replace("In-Reply-To", "<other@prospect.example>"))
    result = lookup(api, query(in_reply_to=CUSTOMER_MSG))
    assert (result.finding, result.reason_code) == (UNKNOWN, "GMAIL_CORRELATED_MISMATCH:IN_REPLY_TO")


def test_a_reply_in_another_thread_is_never_confirmed() -> None:
    api = FakeGmailApi()
    lost_reply(api)
    gmail_id = only_sent(api)
    stored = api.messages[gmail_id]
    api.messages[gmail_id] = StoredMessage(gmail_id, "t-elsewhere", stored.labels, stored.internal_ms, stored.raw)
    result = lookup(api, query(in_reply_to=CUSTOMER_MSG))
    assert (result.finding, result.reason_code) == (UNKNOWN, "GMAIL_CORRELATED_MISMATCH:THREAD")


def test_the_thread_is_skipped_only_when_the_customer_message_is_gone() -> None:
    api = FakeGmailApi()
    customer = lost_reply(api)
    del api.messages[customer]  # deleted from the mailbox since: the thread cannot be checked
    assert lookup(api, query(in_reply_to=CUSTOMER_MSG)).finding is FOUND  # In-Reply-To still is


def test_an_unreadable_or_ambiguous_customer_thread_fails_closed() -> None:
    api = FakeGmailApi()
    lost_reply(api)
    api.fail_once["get_metadata"] = [GmailError(GmailCode.TEMPORARY_PROVIDER_ERROR, status=503, delivery=Delivery.UNKNOWN)]
    assert lookup(api, query(in_reply_to=CUSTOMER_MSG)).finding is UNKNOWN
    api.deliver(customer_email(message_id=CUSTOMER_MSG), thread_id="t-second")  # one Message-ID in two threads
    assert lookup(api, query(in_reply_to=CUSTOMER_MSG)).finding is UNKNOWN


def test_the_service_passes_the_triggers_in_reply_to_for_replies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.gmail.test_cross_stage import first_touch_sent

    seen: list[ReconciliationQuery | None] = []
    real = GmailReconciler.lookup

    def spy(self, request_id, rfc_message_id, *, query=None):  # noqa: ANN001, ANN202
        seen.append(query)
        return real(self, request_id, rfc_message_id, query=query)

    monkeypatch.setattr(GmailReconciler, "lookup", spy)
    api = FakeGmailApi()
    w = gmail_world(tmp_path, api)
    w.app.email_sync()
    first_touch_sent(w, api)  # a campaign touch (no In-Reply-To is recomputed for it)
    [touch] = campaign_messages(w.db, w.lead)
    with w.db.transaction() as uow:
        [touch_attempt] = uow.dispatch_attempts.list_for_outbound(touch.outbound_id)
    api.deliver(customer_email(sender=PROSPECT, message_id="<reply-1@acme-prospect.example>",
                               in_reply_to=touch_attempt.provider_rfc_message_id))
    w.app.email_sync()
    approve_pending(w)
    api.send_script.append(Send.ACCEPT_THEN_LOSE_RESPONSE)
    assert w.execute(dispatch=True).subsystem_outcome == "UNKNOWN"
    assert w.app.reconcile().accepted == 1
    [q] = [x for x in seen if x is not None]
    assert q.in_reply_to == "<reply-1@acme-prospect.example>"  # the customer message the reply answers
    w.app.stop()
