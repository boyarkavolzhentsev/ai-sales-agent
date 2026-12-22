"""Deterministic follow-up draft text. No LLM, no knowledge claims: a follow-up only
restates availability, so it cannot introduce unsupported facts. It still passes the
Stage 5 deterministic claim check, and the operator reviews it like any draft (V1).

Stage 22b.1: the text is in the customer's established language (see
``app.conversation.language``), from the approved templates below, and ends with the
reply sign-off of that language followed by the configured sender and company."""

from app.llm import SenderIdentity
from app.llm.claim_check import ClaimCheckResult, check_draft_claims
from app.llm.composer import reply_subject, sign_off

# The approved follow-up body (greeting and text, without the sign-off), by language.
FOLLOW_UP_BODIES: dict[str, str] = {
    "en": (
        "Hello,\n\n"
        "I wanted to follow up on my previous message. If you have any questions, "
        "I would be glad to help."
    ),
    "uk": (
        "Добрий день!\n\n"
        "Хочу нагадати про свій попередній лист. Якщо у вас є запитання, "
        "я з радістю допоможу."
    ),
    "ru": (
        "Здравствуйте!\n\n"
        "Хочу напомнить о своём предыдущем письме. Если у вас есть вопросы, "
        "я с радостью помогу."
    ),
    "da": (
        "Hej,\n\n"
        "Jeg vil gerne følge op på min tidligere besked. Hvis du har spørgsmål, "
        "hjælper jeg gerne."
    ),
}
# The subject when the thread has none, by language.
FALLBACK_SUBJECTS: dict[str, str] = {
    "en": "Following up",
    "uk": "Нагадування щодо нашого листування",
    "ru": "Напоминание о нашей переписке",
    "da": "Opfølgning",
}
FOLLOW_UP_LANGUAGES = frozenset(FOLLOW_UP_BODIES)


def compose_follow_up(previous_subject: str, sender: SenderIdentity, language: str) -> tuple[str, str]:
    """The follow-up subject and body in ``language`` (a primary tag of FOLLOW_UP_LANGUAGES;
    anything else is a programming error: the caller escalates an unsupported language).

    The subject is the one of the message being followed up (the last one the customer received
    from us), as written, made a reply by the same rule as every reply (``Re:`` kept, never
    doubled): its capitalization is the original one and the conversation keeps one subject."""
    if language not in FOLLOW_UP_LANGUAGES:
        raise ValueError(f"no follow-up template for {language!r}")
    subject = reply_subject(previous_subject, FALLBACK_SUBJECTS[language])
    body = f"{FOLLOW_UP_BODIES[language]}\n\n{sign_off(sender, language)}"
    return subject, body


def check_follow_up(subject: str, body: str, sender: SenderIdentity) -> ClaimCheckResult:
    return check_draft_claims(subject, body, (), trusted_references=(sender.company_name, sender.sender_name))
