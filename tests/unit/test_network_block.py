"""Unit tests cannot reach the network. See docs/decisions/05-testing-strategy.md."""

import socket

import pytest

from tests.conftest import NetworkBlockedError


def test_network_is_blocked_in_unit_tests():
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(("127.0.0.1", 9))
    with socket.socket() as sock, pytest.raises(NetworkBlockedError):
        sock.connect(("127.0.0.1", 9))
