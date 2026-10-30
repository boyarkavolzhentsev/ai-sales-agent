"""The public HTTP contract of the website channel: strict, bounded, and free of internal ids.

One message endpoint serves contact forms, chat widgets and inquiry forms: the differences are
the website's business and travel in ``metadata`` (UNTRUSTED: see the inbox).
"""

import hashlib
import json
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.models.types import EmailAddress, LocaleTag

# Replies are plain text: the only format this channel delivers.
REPLY_FORMAT = "text/plain"
MAX_BODY_BYTES = 16 * 1024
MAX_MESSAGE_CHARS = 8_000
MAX_NAME_CHARS = 120
MAX_METADATA_ITEMS = 10
MAX_METADATA_VALUE_CHARS = 1024

# The website's own identifiers: opaque, bounded, and safe in a URL and a log line.
ExternalId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
_MetadataKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
_MetadataValue = Annotated[str, StringConstraints(max_length=MAX_METADATA_VALUE_CHARS)]


def _printable(value: str) -> str:
    """Newlines and tabs are text; other control characters and NUL are not."""
    if any(ord(c) < 32 and c not in "\n\t\r" or ord(c) == 127 for c in value):
        raise ValueError("control characters are not allowed")
    if not value.strip():
        raise ValueError("must not be blank")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class WebsiteMessageRequest(_Strict):
    conversation_id: ExternalId
    message_id: ExternalId
    visitor_id: ExternalId
    message: Annotated[str, StringConstraints(max_length=MAX_MESSAGE_CHARS), AfterValidator(_printable)]
    # Set ``email_verified`` only when YOUR backend proved the visitor controls the address (a
    # logged-in customer, a confirmed link). Anything else is just text the visitor typed.
    email: EmailAddress | None = None
    email_verified: bool = False
    name: Annotated[str, StringConstraints(max_length=MAX_NAME_CHARS), AfterValidator(_printable)] | None = None
    locale: LocaleTag | None = None
    metadata: Annotated[dict[_MetadataKey, _MetadataValue], Field(max_length=MAX_METADATA_ITEMS)] = {}

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.email_verified and self.email is None:
            raise ValueError("email_verified requires an email")
        return self

    def payload_hash(self) -> str:
        """Identifies the content of one message_id: a repeat must be byte-for-byte the same
        message in meaning (key order and formatting do not matter)."""
        canonical = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WebsiteAcceptedResponse(_Strict):
    message_id: str
    conversation_id: str
    status: str = "ACCEPTED"
    duplicate: bool = False


class WebsiteReply(_Strict):
    reply_id: str
    in_reply_to: str | None
    message: str
    format: str
    created_at: str


class WebsiteRepliesResponse(_Strict):
    conversation_id: str
    replies: tuple[WebsiteReply, ...]
