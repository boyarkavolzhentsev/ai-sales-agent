"""Telegram identity -> Stage 7 credential.

A Telegram update fetched with our bot token is Telegram's statement of who acted. The
console turns it into an ``OperatorCredential`` (scheme "telegram", token
"<user id>:<chat id>"); ``TelegramOperatorAuthenticator`` maps it to an operator id only
from the one place operators work:

- private mode (no group configured): a configured user in their own private chat, where
  the chat id equals the user id;
- group mode (``TELEGRAM_OPERATOR_GROUP_ID``): a configured user inside exactly the
  configured group (any other group, a migrated supergroup with a new id, and every
  private chat are refused).

Only the numeric user id authorizes: display names, usernames and message text are never
used. Stage 7 then still checks the operator id against its own allow-list, so this adds a
way to authenticate, never a way around it.
"""

import re
from collections.abc import Mapping

from pydantic import SecretStr

from app.operator.auth import OperatorAuthenticator
from app.operator.models import OperatorCredential

SCHEME = "telegram"
GROUP_CHAT_TYPES = frozenset({"group", "supergroup"})
_USER = re.compile(r"^[0-9]{1,19}$")
_CHAT = re.compile(r"^-?[0-9]{1,19}$")


def credential_for(user_id: int, chat_id: int) -> OperatorCredential:
    return OperatorCredential(scheme=SCHEME, token=SecretStr(f"{user_id}:{chat_id}"))


class TelegramOperatorAuthenticator:
    def __init__(self, operators: Mapping[int, str], *, group_id: int | None = None) -> None:
        if group_id is not None and group_id >= 0:
            raise ValueError("a Telegram group id is negative")
        self._operators = dict(operators)
        self._group = group_id

    @property
    def group_id(self) -> int | None:
        """The shared review group (group mode), or None (private mode)."""
        return self._group

    def configured(self) -> dict[int, str]:
        """Telegram user id -> operator id, as configured."""
        return dict(self._operators)

    def destinations(self) -> tuple[int, ...]:
        """Where review cards go: the group alone in group mode, else each operator's private chat."""
        return (self._group,) if self._group is not None else tuple(sorted(self._operators))

    def is_review_chat(self, chat_id: int | None, chat_type: str | None) -> bool:
        """The chat operators act in: the configured group (group mode) or a private chat."""
        if chat_id is None:
            return False
        if self._group is not None:
            return chat_type in GROUP_CHAT_TYPES and chat_id == self._group
        return chat_type == "private"

    def operator_for(self, user_id: int | None, chat_id: int | None, chat_type: str | None) -> str | None:
        if user_id is None or not self.is_review_chat(chat_id, chat_type):
            return None
        return self._identity(user_id, chat_id)  # type: ignore[arg-type]

    def _identity(self, user_id: int, chat_id: int) -> str | None:
        if self._group is not None:
            return self._operators.get(user_id) if chat_id == self._group else None
        return self._operators.get(user_id) if user_id == chat_id else None

    def authenticate(self, credential: OperatorCredential) -> str | None:
        parsed = _parse(credential)
        return None if parsed is None else self._identity(*parsed)

    def reference(self, credential: OperatorCredential) -> str | None:
        """A safe audit reference to who acted (the numeric Telegram user id, nothing else),
        only for a credential that authenticates."""
        parsed = _parse(credential)
        if parsed is None or self._identity(*parsed) is None:
            return None
        return f"telegram-user:{parsed[0]}"


def _parse(credential: OperatorCredential) -> tuple[int, int] | None:
    if credential.scheme != SCHEME:
        return None
    user, _, chat = credential.token.get_secret_value().partition(":")
    if not (_USER.fullmatch(user) and _CHAT.fullmatch(chat)):
        return None
    return int(user), int(chat)


class SchemeAuthenticator:
    """Routes a credential to the authenticator of its scheme: Telegram credentials to
    Telegram, everything else to the previously configured authenticator (e.g. an injected
    one in tests; DenyAll in production)."""

    def __init__(self, telegram: TelegramOperatorAuthenticator, fallback: OperatorAuthenticator) -> None:
        self._telegram = telegram
        self._fallback = fallback

    def authenticate(self, credential: OperatorCredential) -> str | None:
        if credential.scheme == SCHEME:
            return self._telegram.authenticate(credential)
        return self._fallback.authenticate(credential)

    def reference(self, credential: OperatorCredential) -> str | None:
        if credential.scheme == SCHEME:
            return self._telegram.reference(credential)
        reference = getattr(self._fallback, "reference", None)
        return reference(credential) if callable(reference) else None
