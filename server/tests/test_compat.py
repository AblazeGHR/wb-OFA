"""Windows Proactor 关闭噪音补丁：RST 时 shutdown 失败不能让 asyncio 打 ERROR。"""
from __future__ import annotations

import socket
import sys
from asyncio.proactor_events import _ProactorBasePipeTransport

import pytest

from ofa import compat


class _Sock:
    def __init__(self, error: OSError | None = None) -> None:
        self.error = error
        self.closed = False
        self.shutdown_calls = 0

    def fileno(self) -> int:
        return 1

    def shutdown(self, how: int) -> None:
        self.shutdown_calls += 1
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        self.closed = True


class _Proto:
    def __init__(self) -> None:
        self.exc = object()

    def connection_lost(self, exc) -> None:  # noqa: ANN001
        self.exc = exc


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Proactor 补丁')
def test_connection_lost_survives_socket_reset(monkeypatch) -> None:
    original = _ProactorBasePipeTransport._call_connection_lost
    monkeypatch.setattr(compat, '_INSTALLED', False)
    monkeypatch.setattr(_ProactorBasePipeTransport, '_call_connection_lost', original)
    try:
        compat.install_windows_proactor_quiet()
        transport = object.__new__(_ProactorBasePipeTransport)
        transport._called_connection_lost = False
        transport._protocol = _Proto()
        transport._sock = _Sock(ConnectionResetError(10054, 'reset'))
        transport._server = None

        _ProactorBasePipeTransport._call_connection_lost(transport, None)

        assert transport._sock is None
        assert transport._called_connection_lost is True
    finally:
        _ProactorBasePipeTransport._call_connection_lost = original
        compat._INSTALLED = False


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Proactor 补丁')
def test_connection_lost_still_closes_normally(monkeypatch) -> None:
    original = _ProactorBasePipeTransport._call_connection_lost
    monkeypatch.setattr(compat, '_INSTALLED', False)
    monkeypatch.setattr(_ProactorBasePipeTransport, '_call_connection_lost', original)
    try:
        compat.install_windows_proactor_quiet()
        transport = object.__new__(_ProactorBasePipeTransport)
        transport._called_connection_lost = False
        transport._protocol = _Proto()
        sock = _Sock()
        transport._sock = sock
        transport._server = None

        _ProactorBasePipeTransport._call_connection_lost(transport, None)

        assert sock.shutdown_calls == 1
        assert sock.closed is True
    finally:
        _ProactorBasePipeTransport._call_connection_lost = original
        compat._INSTALLED = False
