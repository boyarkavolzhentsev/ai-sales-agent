"""Stage 22a: the real Gmail client follows ``nextPageToken``. Gmail may answer a search with a
short (even empty) page while more results exist, so a single page is never taken as the whole
result. Reconciliation candidate searches and the customer-thread lookup therefore see every
result up to their limit, and a search that cannot be paged through within the bound fails
closed (UNKNOWN), never as a partial list."""

import base64

import pytest

from app.dispatch.transport import ReconciliationFinding
from app.integrations.gmail.client import MAX_SEARCH_PAGES
from app.integrations.gmail.errors import GmailCode, GmailError
from app.integrations.gmail.reconciliation import MAX_CANDIDATES, GmailReconciler
from tests.gmail.fakes import FakeGmailApi
from tests.gmail.test_client import Response, client
from tests.gmail.test_reconciliation_correlation import lost, only_sent, query

EMPTY = Response(200, {"resultSizeEstimate": 0})


def page(*ids: str, token: str | None = None) -> Response:
    data: dict[str, object] = {"messages": [{"id": i, "threadId": "t"} for i in ids]}
    if token:
        data["nextPageToken"] = token
    return Response(200, data)


def searches(session) -> list[dict[str, object]]:  # noqa: ANN001
    return [r["params"] for r in session.requests if r["url"].endswith("/messages")]


# ---- The client ----------------------------------------------------------------------------------------------------


def test_a_short_page_with_a_next_page_token_is_followed() -> None:
    gmail, session, _ = client(page("m1", "m2", token="p2"), page("m3"))
    assert gmail.find_message_ids("q", max_results=5, include_spam_trash=True) == ("m1", "m2", "m3")
    first, second = searches(session)
    assert "pageToken" not in first and first["maxResults"] == 5
    assert (second["pageToken"], second["maxResults"], second["q"], second["includeSpamTrash"]) == ("p2", 3, "q", "true")


def test_an_empty_page_with_a_next_page_token_is_not_the_end() -> None:
    gmail, session, _ = client(page(token="p2"), page(token="p3"), page("m1"))
    assert gmail.find_message_ids("q", max_results=3, include_spam_trash=False) == ("m1",)
    assert [s.get("pageToken") for s in searches(session)] == [None, "p2", "p3"]


def test_no_further_request_once_enough_ids_are_collected() -> None:
    gmail, session, _ = client(page("m1", token="p2"), page("m2", "m3", token="p3"), page("never"))
    assert gmail.find_message_ids("q", max_results=3, include_spam_trash=True) == ("m1", "m2", "m3")
    assert len(session.requests) == 2


def test_a_page_larger_than_requested_is_capped_and_repeated_ids_are_counted_once() -> None:
    gmail, _, _ = client(page("m1", "m2", token="p2"), page("m2", "m3", "m4", "m5"))
    assert gmail.find_message_ids("q", max_results=3, include_spam_trash=True) == ("m1", "m2", "m3")


def test_a_search_still_paging_at_the_bound_fails_closed() -> None:
    gmail, session, _ = client(*(page(token=f"p{n}") for n in range(MAX_SEARCH_PAGES + 1)))
    with pytest.raises(GmailError) as error:
        gmail.find_message_ids("q", max_results=3, include_spam_trash=True)
    assert error.value.code is GmailCode.INCOMPLETE_RESULTS
    assert len(session.requests) == MAX_SEARCH_PAGES  # bounded


# ---- Reconciliation over the real client ---------------------------------------------------------------------------


def reconcile(*outcomes: object, **overrides: object):  # noqa: ANN201
    gmail, session, _ = client(*outcomes)
    q = query(**overrides)
    return GmailReconciler(gmail).lookup(q.request_id, q.rfc_message_id, query=q), session  # type: ignore[arg-type]


def test_a_correlated_message_on_a_later_sent_page_is_found() -> None:
    fake = FakeGmailApi()
    lost(fake)
    gmail_id = only_sent(fake)
    stored = fake.messages[gmail_id]
    raw = Response(200, {"id": gmail_id, "threadId": stored.thread_id, "labelIds": list(stored.labels),
                         "internalDate": str(stored.internal_ms), "raw": base64.urlsafe_b64encode(stored.raw).decode()})
    result, session = reconcile(EMPTY, page(token="p2"), page(gmail_id), raw)
    assert (result.finding, result.provider_message_id) == (ReconciliationFinding.ACCEPTED, gmail_id)
    assert searches(session)[2]["pageToken"] == "p2"  # before the fix, the empty first page ended the search


def test_more_candidates_than_can_be_judged_across_pages_is_truncated_without_reading_any() -> None:
    half = MAX_CANDIDATES // 2 + 1
    result, session = reconcile(EMPTY, page(*(f"a{i}" for i in range(half)), token="p2"),
                                page(*(f"b{i}" for i in range(MAX_CANDIDATES))))
    assert (result.finding, result.reason_code) == (ReconciliationFinding.UNKNOWN, "GMAIL_CANDIDATES_TRUNCATED")
    assert all(r["url"].endswith("/messages") for r in session.requests)  # nothing judged on a partial list


@pytest.mark.parametrize("which", ["rfc822msgid", "sent"])
def test_a_candidate_search_that_cannot_be_paged_through_is_unknown(which: str) -> None:
    endless = [page(token=f"p{n}") for n in range(MAX_SEARCH_PAGES)]
    outcomes = [*endless] if which == "rfc822msgid" else [EMPTY, *endless]
    result, _ = reconcile(*outcomes)
    assert (result.finding, result.reason_code) == (ReconciliationFinding.UNKNOWN, "GMAIL_INCOMPLETE_RESULTS")


def metadata(gmail_id: str, thread: str) -> Response:
    return Response(200, {"id": gmail_id, "threadId": thread, "labelIds": ["INBOX"], "payload": {"headers": []}})


def test_the_customer_thread_lookup_follows_pages_and_sees_a_second_thread() -> None:
    result, session = reconcile(EMPTY, EMPTY, page("c1", token="p2"), page("c2"), metadata("c1", "t1"), metadata("c2", "t2"),
                                in_reply_to="<customer@example.com>")
    assert (result.finding, result.reason_code) == (ReconciliationFinding.UNKNOWN, "GMAIL_UNEXPECTED_RESPONSE")
    assert searches(session)[3]["pageToken"] == "p2"


def test_a_customer_thread_lookup_that_cannot_be_paged_through_is_unknown() -> None:
    result, _ = reconcile(EMPTY, EMPTY, *(page(token=f"p{n}") for n in range(MAX_SEARCH_PAGES)),
                          in_reply_to="<customer@example.com>")
    assert (result.finding, result.reason_code) == (ReconciliationFinding.UNKNOWN, "GMAIL_INCOMPLETE_RESULTS")


def test_a_customer_thread_lookup_with_too_many_copies_is_unknown() -> None:
    result, _ = reconcile(EMPTY, EMPTY, page(*(f"c{i}" for i in range(MAX_CANDIDATES + 1))),
                          in_reply_to="<customer@example.com>")
    assert (result.finding, result.reason_code) == (ReconciliationFinding.UNKNOWN, "GMAIL_INCOMPLETE_RESULTS")
