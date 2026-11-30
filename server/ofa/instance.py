"""单实例启动锁：避免双击/自启同时拉起两个 `ofa serve` 抢同一数据目录。"""
from __future__ import annotations

import os
from pathlib import Path

LOCK_NAME = 'ofa.serve.lock'


class AlreadyRunning(RuntimeError):
    def __init__(self, pid: str = '') -> None:
        super().__init__('OFA 已在运行')
        self.pid = pid


class ServeLock:
    def __init__(self, path: Path, handle) -> None:  # type: ignore[no-untyped-def]
        self.path = path
        self._handle = handle

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()
            self._handle = None


def acquire_serve_lock(data_dir: Path | str) -> ServeLock:
    """尝试独占数据目录锁；已有实例时抛 AlreadyRunning（锁文件里是 PID）。"""
    path = Path(data_dir) / LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+b')
    try:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt

            # 锁第 1 个字节；文件为空时 LockFile 也允许，但先写一字节更稳。
            if handle.read(1) == b'':
                handle.seek(0)
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            handle.seek(0)
            pid = handle.read(32).decode('ascii', 'replace').strip('\x00 ')
        except OSError:
            pid = ''
        handle.close()
        raise AlreadyRunning(pid) from None

    try:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode('ascii'))
        handle.flush()
    except OSError:
        pass
    return ServeLock(path, handle)


__all__ = ['AlreadyRunning', 'ServeLock', 'acquire_serve_lock', 'LOCK_NAME']
