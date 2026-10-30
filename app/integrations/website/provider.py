"""Assembling the website adapter for one deployment. Pure: nothing connects here."""

from collections.abc import Callable
from typing import Any

from app.dispatch.transport import EmailTransport
from app.integrations.config import WebsiteProviderConfig
from app.integrations.secrets import WebsiteSecrets
from app.integrations.website.client import callback_session
from app.integrations.website.transport import WebsiteCallbackTransport, WebsitePollingTransport, resolve_host


def build_website_transport(config: WebsiteProviderConfig, secrets: WebsiteSecrets, session_factory: Callable[[], Any] | None = None,
                            resolver: Any = None) -> EmailTransport:
    if config.callback_url is None:
        return WebsitePollingTransport()
    assert secrets.callback_secret is not None  # enforced by the configuration status
    guarded = not config.allow_internal_callback
    session = session_factory() if session_factory is not None else callback_session(guard_peers=guarded)
    return WebsiteCallbackTransport(config.callback_url, secrets.callback_secret.get_secret_value(),
                                    timeout_seconds=config.timeout_seconds, session=session, guard_targets=guarded,
                                    resolver=resolver or resolve_host)
