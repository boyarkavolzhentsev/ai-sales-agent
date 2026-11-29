"""Non-secret provider configuration (immutable). Secrets live in ``secrets.py`` only.

Field types are checked here; which fields a selected provider needs, and that an
unselected provider carries no settings, is decided by ``evaluate`` (one place for the
cross-field rules, with stable codes)."""

import hashlib
import json
from pathlib import Path
from typing import Annotated

from pydantic import Field, PositiveInt, StringConstraints

from app.core.models.base import CoreModel
from app.core.models.types import EmailAddress, NonEmptyStr
from app.integrations.providers import (
    EmailProviderId,
    EmbeddingsProviderId,
    KnowledgeProviderId,
    LLMProviderId,
    OperatorProviderId,
    WebsiteProviderId,
)

FINGERPRINT_PREFIX = "cfg-"


class EmailProviderConfig(CoreModel):
    provider: EmailProviderId = EmailProviderId.NONE
    # The mailbox the provider account serves; must be one of the runtime's mailboxes.
    address: EmailAddress | None = None
    # Local OAuth client file (contents are secret, never read in Stage 15) and the local
    # file a future OAuth flow stores its token in.
    credentials_file: Path | None = None
    token_file: Path | None = None
    poll_interval_seconds: Annotated[int, Field(ge=15, le=3600)] = 60
    # Bound of every Gmail API call (connect and read).
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30


# A provider model id (e.g. "gpt-4.1-mini", "claude-sonnet-4-5", "gemini-2.5-flash",
# "ft:gpt-4o-mini:org:name:id"): never a path or URL; the configured model is always used.
ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")]


class LLMProviderConfig(CoreModel):
    provider: LLMProviderId = LLMProviderId.NONE
    model: ModelName | None = None
    timeout_seconds: Annotated[int, Field(ge=1, le=300)] = 30
    max_output_tokens: Annotated[int, Field(ge=256, le=32_768)] = 4096


class TelegramOperator(CoreModel):
    """One authorized operator: the numeric Telegram user id and the Stage 7 operator id it
    acts as. In private mode it is also that operator's chat (a private chat id equals the
    user id); in group mode it is only who may act inside the configured group."""

    chat_id: PositiveInt
    operator_id: NonEmptyStr


class OperatorChannelConfig(CoreModel):
    provider: OperatorProviderId = OperatorProviderId.NONE
    # The only Telegram identities that may act as operators.
    operators: tuple[TelegramOperator, ...] = ()
    # Group mode: the one shared review group (Telegram group and supergroup ids are
    # negative). When set, cards go only there and only actions taken there count; when
    # None, each operator works in their own private chat.
    group_id: Annotated[int, Field(lt=0)] | None = None
    # Bound of every Telegram Bot API call.
    timeout_seconds: Annotated[int, Field(ge=1, le=60)] = 20


class KnowledgeProviderConfig(CoreModel):
    provider: KnowledgeProviderId = KnowledgeProviderId.LOCAL
    # The deployment's approved knowledge directory (ingested into the local index).
    directory: Path | None = None


class EmbeddingsProviderConfig(CoreModel):
    provider: EmbeddingsProviderId = EmbeddingsProviderId.NONE
    # The provider's embedding model id; part of every stored vector's identity.
    model: ModelName | None = None
    # Optional reduced output size (models that support it); None = the model's native size.
    dimensions: Annotated[int, Field(ge=1, le=8192)] | None = None
    # Bound of every embeddings API call.
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30
    # Minimum cosine similarity for a chunk to count as relevant at all (the knowledge gate
    # still decides sufficiency). Model-dependent; tune per deployment.
    min_similarity: Annotated[float, Field(gt=0.0, lt=1.0)] = 0.30


class WebsiteProviderConfig(CoreModel):
    provider: WebsiteProviderId = WebsiteProviderId.NONE
    # Where approved replies are delivered; None means the website polls for them.
    callback_url: NonEmptyStr | None = None
    # Explicit opt-in to a callback on a private or loopback address (never in production
    # without HTTPS). Off by default: see app.integrations.website.urls.
    allow_internal_callback: bool = False
    # Bound of every callback request.
    timeout_seconds: Annotated[int, Field(ge=1, le=60)] = 10
    # Browser origins for CORS. Empty (the default): no cross-origin browser access at all.
    allowed_origins: tuple[NonEmptyStr, ...] = ()

    @property
    def endpoint(self) -> str | None:
        """Our side of a website conversation (what ``mailbox`` is for email)."""
        return None if self.provider is WebsiteProviderId.NONE else f"website:{self.provider.value.lower()}"

    @property
    def slug(self) -> str:
        return self.provider.value.lower()


class IntegrationConfig(CoreModel):
    """Every provider selection and its non-secret settings for one deployment."""

    email: EmailProviderConfig = EmailProviderConfig()
    llm: LLMProviderConfig = LLMProviderConfig()
    operator: OperatorChannelConfig = OperatorChannelConfig()
    knowledge: KnowledgeProviderConfig = KnowledgeProviderConfig()
    embeddings: EmbeddingsProviderConfig = EmbeddingsProviderConfig()
    website: WebsiteProviderConfig = WebsiteProviderConfig()

    def fingerprint(self) -> str:
        """Identifies the deployment's provider configuration. Built from non-secret
        settings only: rotating a key or token does not change it, and nothing secret can
        be recovered from it (secrets are never part of this model)."""
        data = self.model_dump(mode="json")
        if data["operator"]["group_id"] is None:  # private mode: the fingerprint it always had
            del data["operator"]["group_id"]
        text = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return FINGERPRINT_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
