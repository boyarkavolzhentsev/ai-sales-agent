"""The HTTP session callbacks go through. Everything that keeps a callback bounded and on target
lives here, so no caller can forget it: no redirects, no retries, no proxies from the
environment, and a guard on the address each connection actually reached.

The guard runs on the connected socket, before a single byte of the request is written. That is
what makes DNS rebinding useless: the hostname may resolve to anything at connect time, and a
non-public peer is dropped. (TLS would usually stop this too, but only by accident.)
"""

from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError
from urllib3.poolmanager import PoolManager

from app.integrations.website.urls import is_public_address


class _PublicPeerOnly:
    """Mixin for urllib3 connections: refuses a socket connected to a non-public address."""

    def _new_conn(self) -> Any:
        sock = super()._new_conn()  # type: ignore[misc]
        peer = sock.getpeername()[0]
        if not is_public_address(peer):
            sock.close()
            raise NewConnectionError(self, "callback peer is not a public address")  # type: ignore[arg-type]
        return sock


class _GuardedHTTPConnection(_PublicPeerOnly, HTTPConnection):
    pass


class _GuardedHTTPSConnection(_PublicPeerOnly, HTTPSConnection):
    pass


class _GuardedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTPConnection


class _GuardedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection


class _GuardedAdapter(HTTPAdapter):
    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> None:
        self.poolmanager = PoolManager(num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _GuardedHTTPPool, "https": _GuardedHTTPSPool}


def callback_session(*, guard_peers: bool) -> requests.Session:
    """``guard_peers`` is off only for the explicit internal-callback opt-in."""
    session = requests.Session()
    session.trust_env = False  # a proxy from the environment would bypass the peer guard
    adapter = _GuardedAdapter(max_retries=0) if guard_peers else HTTPAdapter(max_retries=0)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
