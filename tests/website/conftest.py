"""The local ASGI client runs an event loop. On Windows that loop's internal self-pipe is a loopback
socket pair, which the suite-wide network block refuses. Exactly that one call is let through:
every other connection in these tests is still refused."""

import socket

import pytest

_REAL_CONNECT = socket.socket.connect
_REAL_SOCKETPAIR = socket.socketpair


@pytest.fixture(autouse=True)
def _event_loop_self_pipe(_no_network: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def pair(*args: object, **kwargs: object) -> tuple[socket.socket, socket.socket]:
        with monkeypatch.context() as local:
            local.setattr(socket.socket, "connect", _REAL_CONNECT)
            return _REAL_SOCKETPAIR(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "socketpair", pair)
