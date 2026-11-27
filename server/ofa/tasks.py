"""任务编排：把签到/活跃/保活/轮换包成 job（进度、去重、并发控制）。

API、CLI（走 API）与调度器共用这一层，保证三条入口的语义一致：

- 去重键 `任务:目标`：同一账号的签到不会被重复提交；全账号任务同理；
- 每账号互斥：签到与保活即便同时被触发，也不会并行操作同一个账号；
- 进度：全账号任务 `total` 为账号数，逐号 `progress`；
- 串行锁：签到/保活/轮换共用一把 `asyncio.Lock`，同一时刻只有一类运营任务在跑
  （调度器本就串行，这把锁挡住的是 API 手动触发与调度撞车）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from .accounts.checkin import CheckinService
from .accounts.refresh import TokenRefresher
from .accounts.rotate import RotateService
from .accounts.store import AccountStore
from .jobs import JobHandle, JobService
from .locks import AccountLocks
from .tencent.credits import CreditsService

log = logging.getLogger(__name__)

TASK_CHECKIN = 'checkin'
TASK_ACTIVE = 'active'
TASK_KEEPALIVE = 'keepalive'
TASK_ROTATE = 'rotate'
TASK_NAMES = (TASK_CHECKIN, TASK_KEEPALIVE, TASK_ACTIVE, TASK_ROTATE)

JOB_TYPES = {
    TASK_CHECKIN: 'checkin.run',
    TASK_ACTIVE: 'active.run',
    TASK_KEEPALIVE: 'keepalive.run',
    TASK_ROTATE: 'rotate.run',
}


class TaskService:
    def __init__(
        self,
        jobs: JobService,
        store: AccountStore,
        checkin: CheckinService,
        refresher: TokenRefresher,
        locks: AccountLocks | None = None,
        rotate: RotateService | None = None,
        credits: CreditsService | None = None,
    ) -> None:
        self.jobs = jobs
        self.store = store
        self.checkin = checkin
        self.refresher = refresher
        self.locks = locks or AccountLocks()
        self.rotate = rotate
        self.credits = credits
        # 运营任务串行锁：签到 / 保活 / 轮换互斥，避免手动触发与调度同时改客户端/凭据
        self._serial = asyncio.Lock()

    # ── 提交 ─────────────────────────────────────────────
    def submit(
        self,
        name: str,
        account_id: str | None = None,
        *,
        source: str = 'manual',
    ) -> tuple[str | None, bool]:
        """提交任务，返回 (jobId, 是否新建)。参数非法时返回 (None, False)。"""
        if name not in TASK_NAMES:
            raise ValueError(f'未知任务：{name}')
        if name == TASK_KEEPALIVE and account_id:
            raise ValueError('保活是全局任务，不支持指定单账号')
        if name == TASK_ROTATE:
            if account_id:
                raise ValueError('自动轮换是全局任务，不支持指定单账号')
            if self.rotate is None:  # pragma: no cover - 装配错误
                raise ValueError('轮换服务未装配')
            job_id, created = self.jobs.submit(
                JOB_TYPES[name],
                self._make_rotate_runner(source),
                dedupe_key=JOB_TYPES[name],
                total=1,
                accounts=(),
                message='排队中',
            )
            return job_id, created

        accounts = self._target_accounts(account_id)
        if account_id and not accounts:
            return None, False
        job_type = JOB_TYPES[name]
        dedupe_key = f'{job_type}:{account_id or "all"}'
        runner = self._make_runner(name, account_id, accounts, source)
        return self.jobs.submit(
            job_type,
            runner,
            dedupe_key=dedupe_key,
            total=len(accounts),
            accounts=accounts,
            message='排队中',
        )

    def submit_checkin(self, account_id: str | None = None) -> tuple[str | None, bool]:
        return self.submit(TASK_CHECKIN, account_id)

    def submit_active(self) -> tuple[str | None, bool]:
        return self.submit(TASK_ACTIVE, None)

    def submit_keepalive(self) -> tuple[str | None, bool]:
        return self.submit(TASK_KEEPALIVE, None)

    def submit_rotate(self, source: str = 'manual') -> tuple[str | None, bool]:
        return self.submit(TASK_ROTATE, None, source=source)

    def submit_credits_refresh(self, source: str = 'manual') -> tuple[str | None, bool]:
        """提交「刷新全部 active 账号积分」任务（手动全量刷新同一 dedupe key）。

        没有 active 账号时返回 `(None, False)`，避免每个周期都产生空 job。
        与手动 `POST /api/accounts/credits/refresh` 共用 `credits.refresh:all`：
        手动任务在跑时这里拿到的 `created=False`，调度器据此跳过本轮、不排队。
        """
        if self.credits is None:  # pragma: no cover - 装配错误
            raise ValueError('积分服务未装配')
        accounts = [item['id'] for item in self.store.list_public() if item['status'] == 'active']
        if not accounts:
            return None, False
        return self.jobs.submit(
            'credits.refresh',
            self._make_credits_refresh_runner(accounts),
            dedupe_key='credits.refresh:all',
            total=len(accounts),
            accounts=accounts,
            message='排队中',
        )

    # ── 运行体 ───────────────────────────────────────────
    def _make_runner(
        self,
        name: str,
        account_id: str | None,
        accounts: list[str],
        source: str,
    ):
        if name == TASK_KEEPALIVE:
            return self._run_keepalive
        if account_id:
            async def runner(handle: JobHandle) -> dict[str, Any]:
                async with self._serial:
                    handle.set_total(1)
                    handle.enter_account(account_id)
                    try:
                        # 单账号签到只做签到：活跃上报是独立任务（active.*），
                        # 不该被一次「签到」按钮顺带触发。
                        result = await self.checkin.run_account(
                            account_id, tasks=('checkin',), source=source
                        )
                    finally:
                        handle.exit_account(account_id)
                    handle.set_progress(1, '完成')
                    return {
                        'accounts': [result],
                        'ok': 1 if result.get('ok') else 0,
                        'failed': 0 if result.get('ok') else 1,
                        'total': 1,
                        'tasks': ['checkin'],
                    }

            return runner

        tasks = ('checkin',) if name == TASK_CHECKIN else ('active',)

        async def runner(handle: JobHandle) -> dict[str, Any]:
            async with self._serial:
                return await self.checkin.run_all(tasks=tasks, handle=handle, source=source)

        return runner

    def _make_credits_refresh_runner(self, accounts: list[str]):
        async def runner(handle: JobHandle) -> dict[str, Any]:
            results: list[dict[str, Any]] = []
            total = len(accounts)
            handle.set_total(total)
            for index, account_id in enumerate(accounts, start=1):
                handle.enter_account(account_id)
                try:
                    result = await self.credits.refresh(  # type: ignore[union-attr]
                        account_id, force=True, reason='auto'
                    )
                except Exception as exc:  # noqa: BLE001 - 单个账号失败继续其余
                    result = {
                        'accountId': account_id,
                        'ok': False,
                        'error': {'code': 'internal_error', 'message': type(exc).__name__},
                    }
                finally:
                    handle.exit_account(account_id)
                results.append(result)
                handle.set_progress(index, f'{index}/{total}')
            ok = sum(1 for item in results if item.get('ok'))
            return {
                'accounts': results,
                'ok': ok,
                'failed': total - ok,
                'total': total,
            }

        return runner

    def _make_rotate_runner(self, source: str):
        async def runner(handle: JobHandle) -> dict[str, Any]:
            if self.rotate is None:  # pragma: no cover - 装配错误
                raise RuntimeError('轮换服务未装配')
            async with self._serial:
                return await self.rotate.run(handle=handle, source=source)

        return runner

    async def _run_keepalive(self, handle: JobHandle) -> dict[str, Any]:
        accounts = self._target_accounts(None)
        handle.set_total(len(accounts))
        results: list[dict[str, Any]] = []
        async with self._serial:
            for index, account_id in enumerate(accounts, start=1):
                handle.enter_account(account_id)
                try:
                    async with self.locks.hold(account_id):
                        results.append(await self.refresher.ensure_fresh(account_id))
                finally:
                    handle.exit_account(account_id)
                handle.set_progress(index, f'{index}/{len(accounts)}')
        refreshed = sum(1 for item in results if item.get('refreshed'))
        failed = sum(1 for item in results if not item.get('ok'))
        return {
            'accounts': results,
            'checked': len(results),
            'refreshed': refreshed,
            'failed': failed,
            'total': len(results),
        }

    # ── 内部 ─────────────────────────────────────────────
    def _target_accounts(self, account_id: str | None) -> list[str]:
        if account_id:
            return [account_id] if self.store.get_row(account_id) is not None else []
        return [item['id'] for item in self.store.list_public() if item['status'] != 'disabled']
