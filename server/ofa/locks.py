"""按账号的互斥锁：同一账号的签到/保活/活跃上报不并行。

为什么需要：签到、保活、手动刷新都会写同一行的凭据与 `token_expires_at`；
两个流程同时跑会互相覆盖（一次用旧 token 刷新、一次已写新 token），
还会对同一账号并发打上游触发风控。

锁只在**编排层**（任务/调度）获取，`TokenRefresher` 等内部构件不再重复加锁——
`asyncio.Lock` 不可重入，嵌套获取会自锁。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator


class AccountLocks:
    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def lock_for(self, account_id: str) -> asyncio.Lock:
        lock = self._locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[account_id] = lock
        return lock

    def busy(self, account_id: str) -> bool:
        lock = self._locks.get(account_id)
        return bool(lock and lock.locked())

    @asynccontextmanager
    async def hold(self, account_id: str) -> AsyncIterator[None]:
        async with self.lock_for(account_id):
            yield

    def purge(self, account_id: str) -> None:
        """账号删除后清掉锁对象（仅在无人持有时安全）。"""
        lock = self._locks.get(account_id)
        if lock is not None and not lock.locked():
            self._locks.pop(account_id, None)
