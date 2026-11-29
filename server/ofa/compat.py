"""Windows asyncio 兼容补丁。

ProactorEventLoop 在连接被对端 RST 后仍会对 socket 调 `shutdown(SHUT_RDWR)`；
Python 3.12 的 `_ProactorBasePipeTransport._call_connection_lost` 没有捕获这个
`ConnectionResetError`，于是 asyncio 的异常处理器会打印：

    ERROR: Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)
    ConnectionResetError: [WinError 10054] 远程主机强迫关闭了一个现有的连接

这是关闭时序的噪音，不影响业务；但会反复刷错误日志。这里只替换该方法，
在 `shutdown()` 外捕获 `OSError`，随后照常 `close()` 并完成状态收尾。
"""
from __future__ import annotations

import socket
import sys

_INSTALLED = False


def install_windows_proactor_quiet() -> None:
    """幂等安装补丁；非 Windows 或无 Proactor 时静默跳过。"""
    global _INSTALLED
    if _INSTALLED or sys.platform != 'win32':
        return
    try:
        from asyncio.proactor_events import _ProactorBasePipeTransport
    except ImportError:  # pragma: no cover - 非 CPython/裁剪运行时
        return

    def _call_connection_lost(self, exc) -> None:  # type: ignore[no-untyped-def]
        if self._called_connection_lost:
            return
        try:
            self._protocol.connection_lost(exc)
        finally:
            sock = self._sock
            try:
                if hasattr(sock, 'shutdown') and sock.fileno() != -1:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        # 对端已 RST：shutdown 失败不影响本地关闭
                        pass
                sock.close()
            finally:
                self._sock = None
                server = self._server
                if server is not None:
                    server._detach()
                    self._server = None
                self._called_connection_lost = True

    _ProactorBasePipeTransport._call_connection_lost = _call_connection_lost  # type: ignore[attr-defined]
    _INSTALLED = True


__all__ = ['install_windows_proactor_quiet']
