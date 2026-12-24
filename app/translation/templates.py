"""Approved follow-up templates in the operators' language (Stage 22b.1 texts, Stage 22c display)."""

from app.conversation.drafts import FOLLOW_UP_BODIES
from app.llm import SenderIdentity
from app.llm.composer import sign_off


def approved_template(body: str, sender: SenderIdentity, target: str) -> str | None:
    """The approved follow-up in ``target`` when ``body`` is exactly an approved follow-up template
    (in any language) with the configured sender's sign-off; else None (a machine translation is
    then needed). Never a guess: one character of difference and it is not the template."""
    if target not in FOLLOW_UP_BODIES:
        return None
    for language, text in FOLLOW_UP_BODIES.items():
        if body == f"{text}\n\n{sign_off(sender, language)}":
            return f"{FOLLOW_UP_BODIES[target]}\n\n{sign_off(sender, target)}"
    return None
