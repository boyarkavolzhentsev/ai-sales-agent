"""Operator authentication and authorization boundary.

Two separate steps, both required for every read and every command:
1. Authentication: a trusted boundary (later the Telegram adapter, which verifies the
   update came from Telegram) turns an opaque credential into an operator ID. Callers
   never pass an operator ID directly, so an arbitrary actor ID proves nothing.
2. Authorization, by role:
   - ``authorize`` (decision rights: every state-changing command, and the default for
     anything not explicitly read-only): the operator ID must be in
     ``OperatorConfig.authorized_operator_ids``. A view-only operator gets
     OperatorViewOnlyError (a subclass of OperatorUnauthorizedError);
   - ``authorize_read`` (read models only): ``authorized_operator_ids`` or
     ``view_only_operator_ids``.

Any failure, including an authenticator error, is an OperatorUnauthorizedError, raised
before any database access. The role lives here, below every channel, so no channel can
let a view-only operator change state.
"""

from typing import Protocol

from app.operator.errors import OperatorUnauthorizedError, OperatorViewOnlyError
from app.operator.models import OperatorConfig, OperatorCredential


class OperatorAuthenticator(Protocol):
    def authenticate(self, credential: OperatorCredential) -> str | None:
        """Return the verified operator ID, or None when the credential is not valid."""
        ...


def authorize(authenticator: OperatorAuthenticator, config: OperatorConfig, credential: object) -> str:
    """The operator ID when it may decide (change state); otherwise fails closed."""
    operator_id = _authenticated(authenticator, credential)
    if operator_id in config.authorized_operator_ids:
        return operator_id
    if operator_id in config.view_only_operator_ids:
        raise OperatorViewOnlyError()
    raise OperatorUnauthorizedError()


def authorize_read(authenticator: OperatorAuthenticator, config: OperatorConfig, credential: object) -> str:
    """The operator ID when it may read (decision-capable or view-only); otherwise fails closed."""
    operator_id = _authenticated(authenticator, credential)
    if operator_id in config.authorized_operator_ids or operator_id in config.view_only_operator_ids:
        return operator_id
    raise OperatorUnauthorizedError()


def _authenticated(authenticator: OperatorAuthenticator, credential: object) -> str:
    if not isinstance(credential, OperatorCredential):
        raise OperatorUnauthorizedError()
    try:
        operator_id = authenticator.authenticate(credential)
    except Exception:  # noqa: BLE001 - an authenticator failure must fail closed
        raise OperatorUnauthorizedError() from None
    if not isinstance(operator_id, str):
        raise OperatorUnauthorizedError()
    return operator_id
