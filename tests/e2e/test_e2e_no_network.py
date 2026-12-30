"""The guard of ``tests/e2e/conftest.py``: no e2e test reaches a network address."""

from __future__ import annotations

import socket

import pytest

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("name", ["connect", "connect_ex"])
def test_no_e2e_test_can_connect(name: str) -> None:
    """An address of this host, where nothing listens, in case the guard is gone."""
    with socket.socket() as sock, pytest.raises(AssertionError, match="tried to connect"):
        getattr(sock, name)(("127.0.0.1", 9))


def test_create_connection_is_stopped_too() -> None:
    with pytest.raises(AssertionError, match="tried to connect"):
        socket.create_connection(("127.0.0.1", 9), timeout=1)


def test_a_socket_pair_still_works() -> None:
    one, other = socket.socketpair()
    with one, other:
        one.sendall(b"x")
        assert other.recv(1) == b"x"
