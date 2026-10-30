"""Item 68: the callback target, at configuration time and at connection time."""

import pytest
from requests.adapters import HTTPAdapter
from urllib3.exceptions import NewConnectionError

from app.integrations.website import client as website_client
from app.integrations.website.client import _GuardedHTTPSConnection, callback_session
from app.integrations.website.urls import (
    CallbackTargetError,
    check_resolved_addresses,
    is_public_address,
    validate_callback_url,
    validate_origin,
)


@pytest.mark.parametrize("url", [
    "https://localhost/hook", "https://LOCALHOST/hook", "https://localhost.localdomain/hook", "https://app.localhost/hook",
    "https://127.0.0.1/hook", "https://127.1.2.3/hook", "https://[::1]/hook", "https://169.254.169.254/latest/meta-data",
    "https://169.254.1.1/hook", "https://10.0.0.8/hook", "https://172.16.0.1/hook", "https://172.31.255.255/hook",
    "https://192.168.1.1/hook", "https://0.0.0.0/hook", "https://[::]/hook", "https://[::ffff:10.0.0.1]/hook",
    "https://[::ffff:127.0.0.1]/hook", "https://[fe80::1]/hook", "https://[fc00::1]/hook", "https://100.64.0.1/hook",
    "https://2130706433/hook", "https://0x7f.0.0.1/hook", "https://0x7f000001/hook", "https://127.1/hook", "https://017700000001/hook",
    "https://intranet/hook", "https://metadata.internal/hook", "https://printer.local/hook", "https://nas.lan/hook",
])
def test_internal_targets_are_refused(url: str) -> None:
    with pytest.raises(CallbackTargetError):
        validate_callback_url(url, allow_internal=False)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://shop.example/hook", "gopher://shop.example/", "javascript:alert(1)",
                                 "data:text/html,x", "http://www.shop.example/hook", "//www.shop.example/hook", "www.shop.example/hook"])
def test_other_schemes_and_plain_http_are_refused(url: str) -> None:
    with pytest.raises(CallbackTargetError):
        validate_callback_url(url, allow_internal=False)


@pytest.mark.parametrize("url", ["https://user:pw@www.shop.example/hook", "https://www.shop.example/hook#frag", "https://www.shop.example:0/hook",
                                 "https://www.shop.example:99999/hook", " https://www.shop.example/hook", "https://www.shop.example/ho ok",
                                 "https://www.shop.example\t/hook", "https:///hook"])
def test_malformed_urls_are_refused(url: str) -> None:
    with pytest.raises(CallbackTargetError):
        validate_callback_url(url, allow_internal=False)


@pytest.mark.parametrize("url", ["https://www.shop.example/agent/replies", "https://hooks.shop.example:8443/r?site=1", "https://93.184.216.34/hook"])
def test_public_https_targets_are_allowed(url: str) -> None:
    validate_callback_url(url, allow_internal=False)


def test_the_opt_in_is_explicit_and_keeps_every_other_rule() -> None:
    validate_callback_url("https://10.0.0.8/hook", allow_internal=True)
    validate_callback_url("http://backend:8000/hook", allow_internal=True)  # a compose network, local mode
    with pytest.raises(CallbackTargetError):
        validate_callback_url("http://backend:8000/hook", allow_internal=True, production=True)  # production: HTTPS always
    validate_callback_url("https://backend/hook", allow_internal=True, production=True)
    with pytest.raises(CallbackTargetError):
        validate_callback_url("file:///etc/passwd", allow_internal=True)
    with pytest.raises(CallbackTargetError):
        validate_callback_url("ftp://backend/hook", allow_internal=True)


@pytest.mark.parametrize("address,public", [
    ("93.184.216.34", True), ("2606:2800:220:1:248:1893:25c8:1946", True), ("127.0.0.1", False), ("10.1.2.3", False),
    ("172.16.0.1", False), ("192.168.0.1", False), ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False),
    ("::1", False), ("::", False), ("fe80::1%eth0", False), ("fd00::1", False), ("::ffff:192.168.0.1", False), ("224.0.0.1", False),
    ("240.0.0.1", False), ("255.255.255.255", False), ("192.0.2.1", False), ("nonsense", False),
])
def test_address_classification(address: str, public: bool) -> None:
    assert is_public_address(address) is public


def test_one_private_answer_among_public_ones_fails_the_lookup() -> None:
    check_resolved_addresses(["93.184.216.34"])
    with pytest.raises(CallbackTargetError):
        check_resolved_addresses(["93.184.216.34", "10.0.0.1"])
    with pytest.raises(CallbackTargetError):
        check_resolved_addresses([])


# ---- The connection guard: what DNS rebinding runs into ---------------------------------------------------------


class _Peer:
    def __init__(self, address: str) -> None:
        self.address, self.closed = address, False

    def getpeername(self) -> tuple[str, int]:
        return self.address, 443

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("address,allowed", [("93.184.216.34", True), ("10.0.0.1", False), ("127.0.0.1", False), ("169.254.169.254", False)])
def test_a_socket_connected_to_a_private_peer_is_dropped_before_any_byte_is_sent(
        monkeypatch: pytest.MonkeyPatch, address: str, allowed: bool) -> None:
    peer = _Peer(address)
    monkeypatch.setattr(website_client.HTTPSConnection, "_new_conn", lambda self: peer)
    connection = _GuardedHTTPSConnection("www.shop.example", 443)
    if allowed:
        assert connection._new_conn() is peer and not peer.closed  # noqa: SLF001
    else:
        with pytest.raises(NewConnectionError):
            connection._new_conn()  # noqa: SLF001
        assert peer.closed


def test_the_session_has_no_retries_no_environment_proxies_and_the_guard_mounted() -> None:
    session = callback_session(guard_peers=True)
    assert session.trust_env is False
    for scheme in ("https://", "http://"):
        adapter = session.get_adapter(f"{scheme}www.shop.example/")
        assert isinstance(adapter, website_client._GuardedAdapter) and adapter.max_retries.total == 0  # noqa: SLF001
        assert adapter.poolmanager.pool_classes_by_scheme["https"] is website_client._GuardedHTTPSPool  # noqa: SLF001


def test_the_opt_in_session_has_no_guard_but_is_still_bounded() -> None:
    session = callback_session(guard_peers=False)
    adapter = session.get_adapter("https://backend/")
    assert type(adapter) is HTTPAdapter and adapter.max_retries.total == 0 and session.trust_env is False


@pytest.mark.parametrize("origin,valid", [("https://www.shop.example", True), ("https://shop.example:8443", True), ("*", False),
                                          ("https://*.shop.example", False), ("https://shop.example/path", False), ("shop.example", False),
                                          ("file://x", False), ("https://u:p@shop.example", False)])
def test_cors_origins_are_explicit(origin: str, valid: bool) -> None:
    if valid:
        validate_origin(origin)
    else:
        with pytest.raises(CallbackTargetError):
            validate_origin(origin)
