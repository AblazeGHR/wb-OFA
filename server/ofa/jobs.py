"""进程内异步任务（进度 / 结果 / 错误），持久化到 `jobs` 表。

为什么先用进程内：M1 只有积分刷新这类短任务，引入外部队列只会增加故障面。
持久化的意义是「重启后仍能查到历史任务」，而不是断点续跑——启动时把残留的
queued/running 标成 error，避免 UI 永远转圈。

去重：同类型 + 同目标（dedupe_key）只允许一个在跑，重复提交返回已有 jobId
（契约：积分刷新「同一账号已有进行中的刷新时返回现有 jobId」）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Iterable

from .config import Settings
from .db import Database
from .ids import new_id, now_iso
from .security.redact import scrub

log = logging.getLogger(__name__)

ACTIVE_STATUSES = frozenset({'queued', 'running'})
JOB_STATUSES = frozenset({'queued', 'running', 'done', 'error', 'cancelled'})

Runner = Callable[['JobHandle'], Awaitable[dict[str, Any]]]


class JobHandle:
    """交给任务体：上报进度、标记当前处理的账号（供删除接口判断 busy）。"""

    def __init__(self, service: 'JobService', job_id: str, total: int) -> None:
        self._service = service
        self.job_id = job_id
        self.total = total
        self.progress = 0
        self.message = ''

    def set_total(self, total: int) -> None:
        self.total = int(total)
        self._service._update(self.job_id, total=self.total)  # noqa: SLF001 - 同一模块内的句柄

    def set_progress(self, progress: int, message: str | None = None) -> None:
        self.progress = int(progress)
        if message is not None:
            self.message = scrub(message)[:500]
        self._service._update(  # noqa: SLF001
            self.job_id, progress=self.progress, message=self.message
        )

    def advance(self, message: str | None = None) -> None:
        self.set_progress(self.progress + 1, message)

    def enter_account(self, account_id: str) -> None:
        self._service._mark_busy(self.job_id, account_id)  # noqa: SLF001

    def exit_account(self, account_id: str) -> None:
        self._service._unmark_busy(self.job_id, account_id)  # noqa: SLF001


class JobService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._tasks: dict[str, asyncio.Task] = {}
        self._dedupe: dict[str, str] = {}
        self._targets: dict[str, set[str]] = {}
        # 完成事件：调度器需要「等这一轮跑完再排下一轮」，但不需要结果 payload
        self._done: dict[str, asyncio.Event] = {}

    # ── 提交 ─────────────────────────────────────────────
    def submit(
        self,
        job_type: str,
        runner: Runner,
        *,
        dedupe_key: str | None = None,
        total: int = 0,
        accounts: Iterable[str] = (),
        message: str = '',
    ) -> tuple[str, bool]:
        """提交任务，返回 (jobId, 是否新建)。重复提交返回正在跑的 jobId。"""
        if dedupe_key:
            existing = self._dedupe.get(dedupe_key)
            if existing and self._status_of(existing) in ACTIVE_STATUSES:
                return existing, False
            self._dedupe.pop(dedupe_key, None)

        loop = asyncio.get_running_loop()
        job_id = new_id('job')
        stamp = now_iso()
        with self.db.write() as conn:
            conn.execute(
                'INSERT INTO jobs (id, type, status, progress, total, message, result_json, error_json,'
                ' created_at, updated_at, finished_at) VALUES (?, ?, ?, 0, ?, ?, NULL, NULL, ?, ?, NULL)',
                (job_id, job_type, 'queued', int(total), scrub(message)[:500], stamp, stamp),
            )
        handle = JobHandle(self, job_id, int(total))
        if dedupe_key:
            self._dedupe[dedupe_key] = job_id
        self._targets[job_id] = set(accounts)
        self._done[job_id] = asyncio.Event()
        task = loop.create_task(self._run(job_id, runner, handle, dedupe_key))
        self._tasks[job_id] = task
        log.info('任务已创建 id=%s type=%s', job_id, job_type)
        return job_id, True

    async def _run(
        self,
        job_id: str,
        runner: Runner,
        handle: JobHandle,
        dedupe_key: str | None,
    ) -> None:
        self._update(job_id, status='running', message='执行中')
        try:
            result = await runner(handle)
        except asyncio.CancelledError:
            self._update(job_id, status='cancelled', message='已取消', finished=True)
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常都要落成结构化错误
            code = getattr(exc, 'code', 'internal_error')
            message = scrub(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')
            error: dict[str, Any] = {'code': str(code), 'message': message[:500]}
            details = getattr(exc, 'details', None)
            if isinstance(details, dict) and details:
                error['details'] = details
            self._update(
                job_id,
                status='error',
                message=message[:500],
                error=error,
                finished=True,
            )
            log.warning('任务失败 id=%s code=%s', job_id, code)
        else:
            self._update(
                job_id,
                status='done',
                progress=handle.total or handle.progress,
                message='完成',
                result=result if isinstance(result, dict) else {'value': result},
                finished=True,
            )
            log.info('任务完成 id=%s', job_id)
        finally:
            self._tasks.pop(job_id, None)
            self._targets.pop(job_id, None)
            if dedupe_key:
                self._dedupe.pop(dedupe_key, None)
            # 先摘掉登记再放行：等待者持有 event 引用，仍会被唤醒；
            # 无人等待的任务不会在 `_done` 里留垃圾。
            event = self._done.pop(job_id, None)
            if event is not None:
                event.set()

    async def wait(self, job_id: str, timeout: float | None = None) -> bool:
        """等待任务进入终态（调度器串行执行用）。超时返回 False，不取消任务。"""
        event = self._done.get(job_id)
        if event is None:
            return True  # 已结束（或不是本进程创建的）：无需等待
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return True

    # ── 查询 ─────────────────────────────────────────────
    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self.db.query_one('SELECT * FROM jobs WHERE id = ?', (job_id,))
        return None if row is None else self._payload(row)

    def latest_by_type(self, job_type: str) -> dict[str, Any] | None:
        """某类型最近一次任务（轮换状态展示用；重启后仍能读到）。"""
        row = self.db.query_one(
            'SELECT * FROM jobs WHERE type = ? ORDER BY created_at DESC, rowid DESC LIMIT 1',
            (job_type,),
        )
        return None if row is None else self._payload(row)

    def list(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        if status:
            if status not in JOB_STATUSES:
                raise ValueError(f'非法 status：{status}')
            rows = self.db.query(
                'SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC, rowid DESC LIMIT ?',
                (status, limit),
            )
        else:
            rows = self.db.query(
                'SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?', (limit,)
            )
        return [self._payload(row) for row in rows]

    def active_for(self, dedupe_key: str) -> str | None:
        """该去重键是否有在跑的任务（切号互斥用）。"""
        job_id = self._dedupe.get(dedupe_key)
        if job_id and self._status_of(job_id) in ACTIVE_STATUSES:
            return job_id
        return None

    def is_account_busy(self, account_id: str) -> bool:
        for job_id, accounts in list(self._targets.items()):
            if account_id in accounts and self._status_of(job_id) in ACTIVE_STATUSES:
                return True
        return False

    # ── 生命周期 ─────────────────────────────────────────
    def recover_stale(self) -> int:
        """启动时把残留的 queued/running 任务标成 error（进程已重启，任务不会继续）。"""
        rows = self.db.query("SELECT id FROM jobs WHERE status IN ('queued', 'running')")
        for row in rows:
            self._update(
                row['id'],
                status='error',
                message='服务重启，任务已中断',
                error={'code': 'job_interrupted', 'message': '服务重启，任务已中断'},
                finished=True,
            )
        return len(rows)

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 关闭阶段吞掉即可
                pass
        for event in self._done.values():
            event.set()
        self._done.clear()
        self._tasks.clear()
        self._targets.clear()
        self._dedupe.clear()

    # ── 内部 ─────────────────────────────────────────────
    def _status_of(self, job_id: str) -> str | None:
        value = self.db.scalar('SELECT status FROM jobs WHERE id = ?', (job_id,))
        return None if value is None else str(value)

    def _mark_busy(self, job_id: str, account_id: str) -> None:
        self._targets.setdefault(job_id, set()).add(account_id)

    def _unmark_busy(self, job_id: str, account_id: str) -> None:
        accounts = self._targets.get(job_id)
        if accounts is not None:
            accounts.discard(account_id)

    def _update(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress: int | None = None,
        total: int | None = None,
        message: str | None = None,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        finished: bool = False,
    ) -> None:
        stamp = now_iso()
        sets = ['updated_at = ?']
        params: list[Any] = [stamp]
        if status is not None:
            sets.append('status = ?')
            params.append(status)
        if progress is not None:
            sets.append('progress = ?')
            params.append(int(progress))
        if total is not None:
            sets.append('total = ?')
            params.append(int(total))
        if message is not None:
            sets.append('message = ?')
            params.append(scrub(message)[:500])
        if result is not None:
            sets.append('result_json = ?')
            params.append(json.dumps(result, ensure_ascii=False))
        if error is not None:
            sets.append('error_json = ?')
            params.append(json.dumps(error, ensure_ascii=False))
        if finished:
            sets.append('finished_at = ?')
            params.append(stamp)
        params.append(job_id)
        with self.db.write() as conn:
            conn.execute(f'UPDATE jobs SET {", ".join(sets)} WHERE id = ?', params)

    @staticmethod
    def _payload(row: Any) -> dict[str, Any]:
        def loads(raw: str | None) -> Any:
            if not raw:
                return None
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return None

        result = loads(row['result_json'])
        error = loads(row['error_json'])
        return {
            'id': row['id'],
            'type': row['type'],
            'status': row['status'],
            'progress': int(row['progress'] or 0),
            'total': int(row['total'] or 0),
            'message': row['message'] or '',
            'result': result if isinstance(result, dict) else ({} if result is None else {'value': result}),
            'error': error if isinstance(error, dict) else None,
            'createdAt': row['created_at'],
            'updatedAt': row['updated_at'],
        }
