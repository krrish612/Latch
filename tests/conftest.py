"""Unit tests must never touch the network. See docs/decisions/05-testing-strategy.md."""

from __future__ import annotations

import socket

import pytest


class NetworkBlockedError(RuntimeError):
    pass


def _blocked(*args, **kwargs):
    raise NetworkBlockedError("Network access is blocked in unit tests.")


@pytest.fixture(autouse=True, scope="session")
def _block_network():
    mp = pytest.MonkeyPatch()
    mp.setattr(socket.socket, "connect", _blocked)
    mp.setattr(socket.socket, "connect_ex", _blocked)
    mp.setattr(socket, "create_connection", _blocked)
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _no_real_api_key(monkeypatch):
    """Make sure no test can pick up a real key from the environment or .env."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("RUN_E2E", raising=False)
