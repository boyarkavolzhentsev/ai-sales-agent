"""Deterministic thread resolution by message identity plus participant ownership.

In-Reply-To and References are looked up as known Internet Message-IDs in the same
mailbox. Several different threads: ambiguous (new thread, escalate). Exactly one thread:
joined only if the normalized sender is already one of that thread's participants; a
matching Message-ID alone never grants access to another contact's history or lead, so a
non-participant is unverified (new thread, own lead, escalate, no LLM call). No match: a
new thread. Subject, sender and body similarity are never used to merge threads.
Provider thread references are recorded on the envelope but not used for email.

A website message names its conversation explicitly (the provider plus the website's
conversation id), so the thread identity is derived from that and nothing else: never from
a name or an address. A sender who is not a participant of that thread is unverified.
"""

from dataclasses import dataclass

from app.core.enums import Channel
from app.core.models import EmailThread
from app.inbound.models import InboundEnvelope, stable_id
from app.persistence import UnitOfWork


@dataclass(frozen=True)
class ThreadMatch:
    thread: EmailThread | None
    ambiguous: bool
    unverified: bool = False


def website_thread_id(envelope: InboundEnvelope) -> str:
    return stable_id("th", "website", envelope.provider, envelope.provider_thread_ref or "")


def find_thread(uow: UnitOfWork, envelope: InboundEnvelope) -> ThreadMatch:
    if envelope.channel is Channel.WEBSITE:
        known = uow.threads.get(website_thread_id(envelope))
        if known is not None and envelope.from_address not in known.participant_addresses:
            return ThreadMatch(thread=None, ambiguous=False, unverified=True)
        return ThreadMatch(thread=known, ambiguous=False)
    candidates = [envelope.in_reply_to, *envelope.references]
    found: dict[str, EmailThread] = {}
    for rfc_message_id in dict.fromkeys(c for c in candidates if c is not None):
        known = uow.messages.get_by_rfc_message_id(rfc_message_id)
        if known is None:
            continue
        thread = uow.threads.get(known.thread_id)
        if thread is not None and thread.mailbox == envelope.mailbox:
            found[thread.thread_id] = thread
    if len(found) > 1:
        return ThreadMatch(thread=None, ambiguous=True)
    thread = next(iter(found.values()), None)
    if thread is not None and envelope.from_address not in thread.participant_addresses:
        return ThreadMatch(thread=None, ambiguous=False, unverified=True)
    return ThreadMatch(thread=thread, ambiguous=False)
