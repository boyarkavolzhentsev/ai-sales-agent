"""Validated top-level runtime configuration.

Shared values (sender identity, mailboxes, limits, sending window, kill switch) are held
once and the existing per-subsystem configuration contracts are built from them, so the
subsystems can never disagree. Only the few per-subsystem tunables live in their own small
sections. Provider selection and non-secret provider settings live in ``integrations``;
provider secrets live apart in ``secrets`` (``SecretStr`` only, never shown in reprs,
dumps or errors). See ``app.integrations``.
"""

from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from app.campaign import CampaignExecutionConfig
from app.conversation import FollowUpConfig
from app.core.models.base import CoreModel
from app.core.models.types import EmailAddress, LocaleTag, NonEmptyStr
from app.core.validation import unique_items
from app.dispatch import DispatchConfig
from app.inbound import InboundConfig
from app.integrations import IntegrationConfig, ProviderSecrets
from app.llm import SenderIdentity
from app.operator import OperatorConfig
from app.commercial import CommercialConfig
from app.pipeline import PipelineConfig
from app.persistence import MEMORY
from app.policy import KillSwitchState, LimitPolicy, SendingWindow


class RuntimeMode(StrEnum):
    """LOCAL (development): a file database for local runs; selected providers that are
    not implemented simply leave their capability unavailable. TEST: may use an in-memory
    database. PRODUCTION: refuses to start unless every required provider category is
    valid and implemented (none is yet), so it fails closed until live integrations exist."""

    LOCAL = "LOCAL"
    TEST = "TEST"
    PRODUCTION = "PRODUCTION"


class DispatchSettings(CoreModel):
    permit_ttl: Annotated[timedelta, Field(gt=timedelta(0), le=timedelta(minutes=30))] = timedelta(minutes=5)
    max_attempts: Annotated[int, Field(ge=1, le=5)] = 3


class FollowUpSettings(CoreModel):
    max_follow_ups: Annotated[int, Field(ge=1, le=5)] = 2
    first_delay: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(days=3)
    interval: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(days=4)
    lease: Annotated[timedelta, Field(gt=timedelta(0), le=timedelta(hours=1))] = timedelta(minutes=5)
    defer_delay: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(hours=1)


class CampaignSettings(CoreModel):
    value_question: NonEmptyStr = "What does the product integrate with?"
    value_questions: dict[str, NonEmptyStr] = {}
    lease: Annotated[timedelta, Field(gt=timedelta(0), le=timedelta(hours=1))] = timedelta(minutes=5)
    defer_delay: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(hours=1)


class WorkerSettings(CoreModel):
    worker_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")] = "local-worker"
    # Upper bound of jobs, conversations or messages one tick phase handles.
    batch_limit: Annotated[int, Field(ge=1, le=500)] = 25


class WebSettings(CoreModel):
    """The website HTTP process. Not a provider setting: it has safe defaults and an image can
    set them for every deployment. API docs are off unless asked for, in production too."""

    host: NonEmptyStr = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 8080
    docs_enabled: bool = False


class LanguageSettings(CoreModel):
    """The language approved knowledge is written in, and every language customers may write in
    and be answered in. Explicit lists only: an unlisted language is never restated."""

    knowledge_locale: LocaleTag = "en"
    conversation_locales: Annotated[tuple[LocaleTag, ...], Field(min_length=1)] = ("en",)
    # Stage 22c: the language of the Telegram operator console. English (default) keeps the console
    # as it was; Ukrainian translates every operator-facing text and shows customer messages and
    # drafts with a verified machine translation beside the authoritative original.
    operator_locale: Literal["en", "uk"] = "en"

    @model_validator(mode="after")
    def _check(self) -> Self:
        primaries = [tag.split("-")[0].casefold() for tag in self.conversation_locales]
        if len(set(primaries)) != len(primaries):
            raise ValueError("conversation_locales must not repeat a language")
        if self.knowledge_locale.split("-")[0].casefold() not in primaries:
            raise ValueError("conversation_locales must include the knowledge locale")
        return self


class RuntimeConfig(CoreModel):
    mode: RuntimeMode
    # Logging-safe identity of this application instance.
    app_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")] = "ai-sales-agent"
    code_version: NonEmptyStr = "local"
    database_path: NonEmptyStr
    # Our own mailboxes: inbound self-loop detection and allowed sender mailboxes.
    mailboxes: Annotated[tuple[EmailAddress, ...], Field(min_length=1), AfterValidator(unique_items)]
    sender: SenderIdentity
    limits: LimitPolicy
    window: SendingWindow
    kill_switch: KillSwitchState
    operator_ids: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1), AfterValidator(unique_items)]
    # Operators who may only read (cards, queue, status); disjoint from ``operator_ids``,
    # which alone may decide (approve, reject, every state-changing command).
    view_only_operator_ids: Annotated[tuple[NonEmptyStr, ...], AfterValidator(unique_items)] = ()
    dispatch: DispatchSettings = DispatchSettings()
    follow_up: FollowUpSettings = FollowUpSettings()
    campaign: CampaignSettings = CampaignSettings()
    worker: WorkerSettings = WorkerSettings()
    web: WebSettings = WebSettings()
    languages: LanguageSettings = LanguageSettings()
    integrations: IntegrationConfig = IntegrationConfig()
    secrets: ProviderSecrets = ProviderSecrets()
    pipeline: PipelineConfig = PipelineConfig()
    commercial: CommercialConfig = CommercialConfig()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.database_path == MEMORY and self.mode is not RuntimeMode.TEST:
            raise ValueError("an in-memory database is only allowed in TEST mode")
        if self.window.timezone != self.limits.timezone:
            raise ValueError("the sending window and the limits must use the same time zone")
        if self.commercial.knowledge_locale.split("-")[0] != self.languages.knowledge_locale.split("-")[0]:
            raise ValueError("the price catalog must read the knowledge language")
        if set(self.view_only_operator_ids) & set(self.operator_ids):
            raise ValueError("an operator id cannot be both decision-capable and view-only")
        return self

    # ---- The existing subsystem contracts, built from the shared values ------------------

    def inbound_config(self) -> InboundConfig:
        return InboundConfig(own_addresses=self.mailboxes, sender=self.sender, code_version=self.code_version,
                             knowledge_locale=self.languages.knowledge_locale,
                             conversation_locales=self.languages.conversation_locales)

    def operator_config(self) -> OperatorConfig:
        return OperatorConfig(authorized_operator_ids=self.operator_ids, view_only_operator_ids=self.view_only_operator_ids,
                              sender=self.sender)

    def dispatch_config(self) -> DispatchConfig:
        return DispatchConfig(
            sender_mailboxes=self.mailboxes, website_endpoint=self.integrations.website.endpoint, sender=self.sender,
            limits=self.limits, window=self.window, kill_switch=self.kill_switch, permit_ttl=self.dispatch.permit_ttl,
            max_attempts=self.dispatch.max_attempts,
        )

    def follow_up_config(self) -> FollowUpConfig:
        return FollowUpConfig(
            sender=self.sender, limits=self.limits, window=self.window, kill_switch=self.kill_switch,
            conversation_languages=self.languages.conversation_locales, **self.follow_up.model_dump(),
        )

    def campaign_config(self) -> CampaignExecutionConfig:
        return CampaignExecutionConfig(
            sender=self.sender, limits=self.limits, window=self.window, kill_switch=self.kill_switch,
            **self.campaign.model_dump(),
        )
