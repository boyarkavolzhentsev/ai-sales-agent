"""The provider factory boundary.

``build_provider_adapters`` is the one place a selected provider becomes an adapter
implementing an existing contract (``EmailTransport``/``DispatchReconciler``, the
provider-neutral ``MailboxReader``, ``LLMTransport`` and the Telegram operator channel).
It never substitutes a fake: a configured provider is not an implemented one, and a
provider that cannot be used now (e.g. not authorized) raises ``ProviderUnavailableError``.

Implemented: LOCAL knowledge (the Stage 4 index), GMAIL email (Stage 16), TELEGRAM
operator channel (Stage 17), the OPENAI, ANTHROPIC and GEMINI LLMs (Stage 18) and OPENAI and
GEMINI embeddings (Stage 19, independent of the LLM selection). Provider code is imported
only when that provider is selected, so an offline deployment never loads it. Building Gmail adapters reads the local token, refreshes it if needed and makes
one read (the account profile) to confirm the mailbox; it never starts the interactive
OAuth flow. Building Telegram adapters makes one ``getMe`` call to prove the bot token
works. Building an LLM or embeddings adapter makes no request at all (no billable call at
startup). Building the website adapter is pure as well: no callback is made until an operator
approved a reply and Stage 8 dispatches it.
"""

from dataclasses import dataclass
from typing import Any

from app.dispatch import DispatchReconciler, EmailTransport
from app.embeddings import EmbeddingTransport
from app.integrations.config import IntegrationConfig
from app.integrations.mailbox import MailboxReader
from app.integrations.providers import (
    EmailProviderId,
    EmbeddingsProviderId,
    KnowledgeProviderId,
    LLMProviderId,
    OperatorProviderId,
    ProviderCategory,
    WebsiteProviderId,
)
from app.integrations.secrets import ProviderSecrets
from app.llm import LLMTransport
from app.operator import OperatorAuthenticator

# (category, provider id) pairs that have an implementation.
IMPLEMENTED: frozenset[tuple[ProviderCategory, str]] = frozenset({
    (ProviderCategory.KNOWLEDGE, KnowledgeProviderId.LOCAL.value),
    (ProviderCategory.EMAIL, EmailProviderId.GMAIL.value),
    (ProviderCategory.OPERATOR_CHANNEL, OperatorProviderId.TELEGRAM.value),
    (ProviderCategory.LLM, LLMProviderId.OPENAI.value),
    (ProviderCategory.LLM, LLMProviderId.ANTHROPIC.value),
    (ProviderCategory.LLM, LLMProviderId.GEMINI.value),
    (ProviderCategory.EMBEDDINGS, EmbeddingsProviderId.OPENAI.value),
    (ProviderCategory.EMBEDDINGS, EmbeddingsProviderId.GEMINI.value),
    (ProviderCategory.WEBSITE, WebsiteProviderId.HTTP.value),
})


def is_implemented(category: ProviderCategory, provider: str) -> bool:
    return (category, provider) in IMPLEMENTED


class ProviderUnavailableError(Exception):
    """A selected, implemented provider cannot be used now. ``code`` is stable and safe."""

    def __init__(self, category: ProviderCategory, code: str) -> None:
        self.category = category
        self.code = code
        super().__init__(f"{category.value}:{code}")


@dataclass(frozen=True)
class ProviderConnectors:
    """Seam beneath the adapters (tests): ``gmail_api(GmailAuth, timeout_seconds)`` returns
    a ``GmailApi``; ``telegram_api(token, timeout_seconds)`` a ``TelegramApi``;
    ``llm_session()`` the HTTP session the LLM adapter posts through; ``embeddings_session()``
    the one the embeddings adapter posts through; ``website_session()`` the one callbacks go
    through and ``website_resolver`` the hostname lookup in front of it. None means the real one."""

    gmail_api: Any = None
    telegram_api: Any = None
    llm_session: Any = None
    embeddings_session: Any = None
    website_session: Any = None
    website_resolver: Any = None


@dataclass(frozen=True)
class ProviderAdapters:
    email_transport: EmailTransport | None = None
    reconciler: DispatchReconciler | None = None
    mailbox: MailboxReader | None = None
    operator_channel: Any = None  # TelegramAdapters (api, bot identity, authenticator)
    llm_transport: LLMTransport | None = None
    embeddings_transport: EmbeddingTransport | None = None
    website_transport: EmailTransport | None = None
    authenticator: OperatorAuthenticator | None = None
    # Selected providers whose adapter does not exist yet: (category, provider id).
    not_implemented: tuple[tuple[ProviderCategory, str], ...] = ()


def selected(config: IntegrationConfig) -> tuple[tuple[ProviderCategory, str], ...]:
    """Every category's selected provider ID, in category order."""
    return (
        (ProviderCategory.EMAIL, config.email.provider.value),
        (ProviderCategory.LLM, config.llm.provider.value),
        (ProviderCategory.OPERATOR_CHANNEL, config.operator.provider.value),
        (ProviderCategory.KNOWLEDGE, config.knowledge.provider.value),
        (ProviderCategory.EMBEDDINGS, config.embeddings.provider.value),
        (ProviderCategory.WEBSITE, config.website.provider.value),
    )


def build_provider_adapters(config: IntegrationConfig, secrets: ProviderSecrets,
                            connectors: ProviderConnectors | None = None) -> ProviderAdapters:
    """Adapters for the selected providers. Pure (no I/O) unless Gmail or Telegram is selected."""
    connectors = connectors or ProviderConnectors()
    missing = tuple((category, provider) for category, provider in selected(config)
                    if provider != "NONE" and not is_implemented(category, provider))
    email: dict[str, Any] = {}
    if config.email.provider is EmailProviderId.GMAIL:
        from app.integrations.gmail.errors import GmailError
        from app.integrations.gmail.provider import build_gmail

        try:
            gmail = build_gmail(config.email, secrets.gmail,
                                **({"api_factory": connectors.gmail_api} if connectors.gmail_api else {}))
        except GmailError as exc:
            raise ProviderUnavailableError(ProviderCategory.EMAIL, exc.code.value) from None
        email = {"email_transport": gmail.transport, "reconciler": gmail.reconciler, "mailbox": gmail.reader}
    channel = None
    if config.operator.provider is OperatorProviderId.TELEGRAM:
        from app.integrations.telegram.errors import TelegramError
        from app.integrations.telegram.provider import build_telegram

        try:
            channel = build_telegram(config.operator, secrets.telegram,
                                     **({"api_factory": connectors.telegram_api} if connectors.telegram_api else {}))
        except TelegramError as exc:
            raise ProviderUnavailableError(ProviderCategory.OPERATOR_CHANNEL, exc.code.value) from None
    llm = build_llm_adapter(config, secrets, connectors)
    embeddings = build_embeddings_adapter(config, secrets, connectors)
    website = None
    if config.website.provider is WebsiteProviderId.HTTP:
        from app.integrations.website.provider import build_website_transport

        website = build_website_transport(config.website, secrets.website, connectors.website_session,
                                          connectors.website_resolver)
    return ProviderAdapters(**email, operator_channel=channel, llm_transport=llm, embeddings_transport=embeddings,
                            website_transport=website, not_implemented=missing)


def build_llm_adapter(config: IntegrationConfig, secrets: ProviderSecrets,
                      connectors: ProviderConnectors | None = None) -> LLMTransport | None:
    """The selected LLM adapter alone (None for NONE). Pure: no request is made."""
    if config.llm.provider is LLMProviderId.NONE:
        return None
    from app.integrations.llm.provider import LLMConfigurationError, build_llm

    connectors = connectors or ProviderConnectors()
    try:
        return build_llm(config.llm, secrets.llm, session=connectors.llm_session() if connectors.llm_session else None)
    except LLMConfigurationError:
        raise ProviderUnavailableError(ProviderCategory.LLM, "INVALID_PROVIDER_CONFIG") from None


def build_embeddings_adapter(config: IntegrationConfig, secrets: ProviderSecrets,
                             connectors: ProviderConnectors | None = None) -> EmbeddingTransport | None:
    """The selected embeddings adapter alone (None for NONE). Pure: no request is made."""
    if config.embeddings.provider is EmbeddingsProviderId.NONE:
        return None
    from app.integrations.embeddings.provider import EmbeddingsConfigurationError, build_embeddings

    connectors = connectors or ProviderConnectors()
    try:
        return build_embeddings(config.embeddings, secrets.embeddings,
                                session=connectors.embeddings_session() if connectors.embeddings_session else None)
    except EmbeddingsConfigurationError:
        raise ProviderUnavailableError(ProviderCategory.EMBEDDINGS, "INVALID_PROVIDER_CONFIG") from None
