"""Gmail implementation of Stage 8's ``DispatchReconciler`` (read-only, never sends).

Gmail replaces the Message-ID the application submits, so it cannot be the only way to find
a sent message. Candidates are found two ways: ``rfc822msgid:`` (if the submitted
Message-ID survived) and the account's sent mail to the recipient around the claim time.
Each candidate's full message is read.

Positive acceptance (ACCEPTED) needs attempt-specific correlation AND integrity:
- correlation: the ``X-Sales-Agent-Dispatch`` header equals this attempt id, or the
  Message-ID equals the one this attempt submitted;
- exactly one correlated candidate (two or more: ambiguous, never guessed);
- that candidate is SENT by this account, from our mailbox, to exactly the recipient (no
  other To, no Cc, no Bcc), with exactly the submitted subject and body;
- for a reply: exactly the submitted In-Reply-To, and the Gmail thread of the customer
  message it answers whenever that message can still be found.

Everything else leaves the attempt unresolved (never "rejected", never resent):
- no candidate at all: NOT_FOUND (Gmail may not have indexed it yet);
- a candidate with the same content but no correlation: NOT_FOUND with
  ``GMAIL_UNCORRELATED_CONTENT_MATCH``, for an operator to review (content alone is never
  proof that THIS attempt was accepted);
- several correlated candidates, or a correlated one that fails integrity: UNKNOWN with a
  stable reason code;
- a search that returned more candidates than can be judged (possibly incomplete):
  UNKNOWN with ``GMAIL_CANDIDATES_TRUNCATED`` (a match might be among the rest);
- any read error, or a search the client could not page through completely: UNKNOWN.
Only codes and ids are reported, never subjects or bodies.
"""

import email.utils
from email import message_from_bytes, policy

from app.dispatch.transport import DISPATCH_HEADER, ReconciliationFinding, ReconciliationQuery, ReconciliationResult
from app.integrations.gmail.client import GmailApi, RawMessage
from app.integrations.gmail.errors import GmailCode, GmailError

MAX_CANDIDATES = 10
# The sent-mail search window around the claim: the request is made right after the claim, and
# Gmail files the message within seconds; the margin covers clock skew and a slow response.
WINDOW_BEFORE_SECONDS = 120
WINDOW_AFTER_SECONDS = 3600


def _normalized(message_id: str) -> str:
    return message_id.strip().strip("<>").strip().lower()


def _body(text: str) -> str:
    """Line endings as stored, without the final line break MIME adds."""
    return text.replace("\r\n", "\n").rstrip("\n")


class GmailReconciler:
    def __init__(self, api: GmailApi) -> None:
        self._api = api

    def lookup(self, request_id: str, rfc_message_id: str, *, query: ReconciliationQuery | None = None) -> ReconciliationResult:
        if query is None or query.request_id != request_id or query.rfc_message_id != rfc_message_id:
            # Without what the attempt submitted, nothing can be validated: never a positive finding.
            return ReconciliationResult(finding=ReconciliationFinding.UNKNOWN, reason_code="GMAIL_RECONCILIATION_QUERY_MISSING")
        try:
            candidates = self._candidates(query)
            if candidates is None:
                return ReconciliationResult(finding=ReconciliationFinding.UNKNOWN, reason_code="GMAIL_CANDIDATES_TRUNCATED")
            messages = [self._api.get_raw(message_id) for message_id in candidates]
            thread = self._customer_thread(query.in_reply_to)
        except GmailError as exc:
            return ReconciliationResult(finding=ReconciliationFinding.UNKNOWN, reason_code=f"GMAIL_{exc.code.value}")
        return _judge(query, messages, thread)

    def _search(self, text: str) -> tuple[str, ...] | None:
        """One more result than can be judged is requested: getting it means the list may be
        incomplete (None), and an incomplete list is never judged."""
        found = self._api.find_message_ids(text, max_results=MAX_CANDIDATES + 1, include_spam_trash=True)
        return None if len(found) > MAX_CANDIDATES else tuple(found)

    def _candidates(self, query: ReconciliationQuery) -> list[str] | None:
        by_id = self._search(f"rfc822msgid:{_normalized(query.rfc_message_id)}")
        claimed = int(query.claimed_at.timestamp())
        sent = self._search(
            f"in:sent to:{query.recipient} after:{claimed - WINDOW_BEFORE_SECONDS} before:{claimed + WINDOW_AFTER_SECONDS}")
        if by_id is None or sent is None:
            return None
        return list(dict.fromkeys((*by_id, *sent)))

    def _customer_thread(self, in_reply_to: str | None) -> str | None:
        """The Gmail thread of the customer message a reply answers (the thread the transport
        sent the reply into), or None when there is none or it cannot be found any more."""
        if not in_reply_to:
            return None
        ids = self._search(f"rfc822msgid:{_normalized(in_reply_to)}")
        if ids is None:
            raise GmailError(GmailCode.INCOMPLETE_RESULTS)  # not every copy could be seen: never guessed
        threads = {self._api.get_metadata(i, ("Message-ID",)).thread_id for i in ids}
        if len(threads) > 1:
            raise GmailError(GmailCode.UNEXPECTED_RESPONSE)  # two threads for one Message-ID: never guessed
        return next(iter(threads), None)


def _judge(query: ReconciliationQuery, messages: list[RawMessage], thread: str | None) -> ReconciliationResult:
    correlated, uncorrelated_match = [], False
    for raw in messages:
        parsed = message_from_bytes(raw.raw, policy=policy.default)
        markers = {str(v).strip() for v in parsed.get_all(DISPATCH_HEADER, [])}
        if query.request_id in markers and len(markers) > 1:
            return ReconciliationResult(finding=ReconciliationFinding.UNKNOWN, reason_code="GMAIL_CONFLICTING_DISPATCH_MARKERS")
        # Another attempt's marker is never this attempt's proof, whatever else matches.
        foreign = bool(markers) and query.request_id not in markers
        ours = not foreign and (query.request_id in markers
                                or _normalized(str(parsed.get("Message-ID", ""))) == _normalized(query.rfc_message_id))
        problem = _integrity_problem(query, raw, parsed, thread)
        if ours:
            correlated.append((raw, parsed, problem))
        elif problem is None:
            uncorrelated_match = True
    if len(correlated) > 1:
        return ReconciliationResult(finding=ReconciliationFinding.UNKNOWN, reason_code="GMAIL_AMBIGUOUS_MATCH")
    if len(correlated) == 1:
        raw, parsed, problem = correlated[0]
        if problem is not None:
            return ReconciliationResult(finding=ReconciliationFinding.UNKNOWN, reason_code=f"GMAIL_CORRELATED_MISMATCH:{problem}")
        stored = str(parsed.get("Message-ID", "")).strip() or None
        return ReconciliationResult(finding=ReconciliationFinding.ACCEPTED, reason_code="GMAIL_SENT_MESSAGE_FOUND",
                                    provider_message_id=raw.message_id, provider_rfc_message_id=stored)
    if uncorrelated_match:
        return ReconciliationResult(finding=ReconciliationFinding.NOT_FOUND, reason_code="GMAIL_UNCORRELATED_CONTENT_MATCH")
    return ReconciliationResult(finding=ReconciliationFinding.NOT_FOUND, reason_code="GMAIL_NOT_FOUND")


def _integrity_problem(query: ReconciliationQuery, raw: RawMessage, parsed, thread: str | None) -> str | None:  # noqa: ANN001
    """None when the candidate is exactly what this attempt submitted, else the first failing check."""
    if "SENT" not in raw.label_ids:
        return "NOT_SENT"
    senders = [address.lower() for _, address in email.utils.getaddresses(parsed.get_all("From", []))]
    if senders != [query.sender_mailbox.lower()]:
        return "SENDER"
    recipients = [address.lower() for _, address in email.utils.getaddresses(parsed.get_all("To", []))]
    if recipients != [query.recipient.lower()] or parsed.get_all("Cc") or parsed.get_all("Bcc"):
        return "RECIPIENT"
    if str(parsed.get("Subject", "")) != query.subject:
        return "SUBJECT"
    try:
        body = parsed.get_body(preferencelist=("plain",))
        text = body.get_content() if body is not None else ""
    except (KeyError, LookupError, ValueError):
        return "BODY"
    if _body(text) != _body(query.body):
        return "BODY"
    if query.in_reply_to is not None and _normalized(str(parsed.get("In-Reply-To", ""))) != _normalized(query.in_reply_to):
        return "IN_REPLY_TO"
    if thread is not None and raw.thread_id != thread:
        return "THREAD"
    return None
