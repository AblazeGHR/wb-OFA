"""进程内定时器（asyncio）：签到 / 保活 / 活跃上报按本地时刻、自动轮换按间隔执行。

设计取舍：
- **不引入 apscheduler 之类的依赖**：三类任务、每日固定时刻，一个 `asyncio` 循环足够；
- **任务串行**：一轮里按 签到 → 保活 → 活跃 顺序提交并等待 job 结束，避免同一账号
  被多个流程同时操作（每账号互斥在 `AccountLocks` 里还有一层）；
- **不阻塞 HTTP**：全部在独立 task 里 await，上游调用本身就是异步的；
- **热生效**：`settings_store` 变更时只唤醒循环重算下一次时刻，不重启服务；
- **不补历史槽**：启动时把「今天已经过去的时刻」标记为已完成，避免一开机就
  对全部账号补跑一遍签到（用户没有预期、也可能撞上风控）；
- **轮换按间隔**：`autoRotate.intervalMinutes`（5..1440），启动/热更新后**等一个
  完整间隔**才首跑，不在启动瞬间就切一次 CLI。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .ids import now_iso
from .jobs import JobService
from .scheduler_runs import (
    COMPLETE_STATUSES,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RETRYING,
    STATUS_RUNNING,
    STATUS_SKIPPED,
    SchedulerRunStore,
    slot_time,
)
from .settings_store import AutoRotateConfig, SchedulerConfig, SettingsStore, TASK_NAMES
from .tasks import TaskService

log = logging.getLogger(__name__)

# 单次睡眠上限：即便没有任务也要周期性醒来重算（时钟跳变、系统休眠）
MAX_SLEEP_SEC = 900.0
# 运行中的 `_due` 只认「刚刚过去这么久」的槽；更早的由启动补跑逻辑处理
CATCH_UP_SEC = 120.0
# 启动补跑窗口：只补最近一个未完成槽，且不能早于 6 小时
CATCH_UP_WINDOW_SEC = 6 * 3600.0
# 失败重试：5 / 10 / 20 分钟，最多 3 次重试（首跑 + 3 次重试 = 4 次执行）
RETRY_DELAYS_MIN = (5, 10, 20)
MAX_RETRIES = 3

TASK_ORDER = ('checkin', 'keepalive', 'active')


def _at(hhmm: str, base: datetime) -> datetime:
    hour, minute = hhmm.split(':')
    return base.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)


def latest_slot(times: tuple[str, ...], now: datetime) -> datetime | None:
    """今天已过去的最晚时刻（没有则 None）。"""
    if not times:
        return None
    passed = [candidate for candidate in (_at(item, now) for item in times) if candidate <= now]
    return max(passed) if passed else None


def next_slot(times: tuple[str, ...], now: datetime) -> datetime | None:
    """下一次执行时刻（今天的下一个，或明天的第一个）。"""
    if not times:
        return None
    upcoming = [candidate for candidate in (_at(item, now) for item in times) if candidate > now]
    if upcoming:
        return min(upcoming)
    return _at(sorted(times)[0], now + timedelta(days=1))


def slot_key(name: str, moment: datetime) -> str:
    return f'{name}@{moment.isoformat(timespec="seconds")}'


@dataclass
class TaskRuntime:
    last_slot: str | None = None
    last_run_at: str | None = None
    last_job_id: str | None = None
    last_skipped: str | None = None


@dataclass
class PendingRun:
    """待执行/待重试的一轮调度（重试排期只在内存；重启后按补跑规则重判）。"""

    name: str
    slot: datetime
    key: str
    attempt: int  # 已使用的重试次数（0 = 首跑）
    next_at: datetime


@dataclass
class CreditsRuntime:
    minutes: int | None = None
    next_at: datetime | None = None
    last_run_at: str | None = None
    last_job_id: str | None = None
    last_result: dict[str, Any] | None = None
    last_skipped: str | None = None


@dataclass
class RotateRuntime:
    config: AutoRotateConfig | None = None
    next_at: datetime | None = None
    last_run_at: str | None = None
    last_job_id: str | None = None
    last_result: dict[str, Any] | None = None
    last_skipped: str | None = None


class Scheduler:
    def __init__(
        self,
        tasks: TaskService,
        settings_store: SettingsStore,
        jobs: JobService,
        *,
        job_timeout: float = 1800.0,
        now_fn: Any = None,
        run_store: SchedulerRunStore | None = None,
    ) -> None:
        self.tasks = tasks
        self.settings_store = settings_store
        self.jobs = jobs
        self.job_timeout = job_timeout
        self._now = now_fn or (lambda: datetime.now())
        self._loop_task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._stopping = False
        self._runtime: dict[str, TaskRuntime] = {name: TaskRuntime() for name in TASK_NAMES}
        self._rotate = RotateRuntime()
        self._credits = CreditsRuntime()
        # 假 jobs（单测）没有 db 时退化为进程内记录；真实 runtime 传同一个 Database
        self.run_store = run_store or SchedulerRunStore(getattr(jobs, 'db', None))
        self._pending: dict[str, PendingRun] = {}
        self._unsubscribe = settings_store.subscribe(self._on_settings_changed)

    # ── 生命周期 ─────────────────────────────────────────
    @property
    def running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._stopping = False
        now = self._now()
        self._plan_startup(now)
        self._schedule_rotate(now)
        self._schedule_credits(now)
        self._loop_task = asyncio.create_task(self._loop(), name='ofa-scheduler')
        log.info('调度器已启动：%s', self._describe_plan())

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        task, self._loop_task = self._loop_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        log.info('调度器已停止')

    def reload(self) -> None:
        """外部改配置后主动唤醒（一般由 settings_store 订阅自动触发）。"""
        self._wake.set()

    @property
    def wake_requested(self) -> bool:
        """是否已请求唤醒（热更新/外部 reload）；供测试与状态展示用。"""
        return self._wake.is_set()

    def close(self) -> None:
        self._unsubscribe()

    # ── 计划与状态 ───────────────────────────────────────
    def plan(self) -> SchedulerConfig:
        return self.settings_store.scheduler_config()

    def next_run_at(self, name: str, now: datetime | None = None) -> str | None:
        schedule = self.plan().task(name)
        if not schedule.enabled or not schedule.times:
            return None
        moment = next_slot(schedule.times, now or self._now())
        return None if moment is None else moment.isoformat(timespec='seconds')

    def next_rotate_at(self) -> str | None:
        if not self.settings_store.auto_rotate().enabled or self._rotate.next_at is None:
            return None
        # 调度内部用 naive 本地时间；对外统一成带时区偏移的 ISO 8601（契约要求）
        moment = self._rotate.next_at
        aware = moment if moment.tzinfo is not None else moment.astimezone()
        return aware.isoformat(timespec='seconds')

    def next_credits_at(self) -> str | None:
        if self.settings_store.credits_auto_refresh_minutes() <= 0 or self._credits.next_at is None:
            return None
        moment = self._credits.next_at
        aware = moment if moment.tzinfo is not None else moment.astimezone()
        return aware.isoformat(timespec='seconds')

    def credits_state(self) -> dict[str, Any]:
        minutes = self.settings_store.credits_auto_refresh_minutes()
        return {
            'enabled': minutes > 0,
            'intervalMinutes': minutes,
            'nextRunAt': self.next_credits_at(),
            'lastRunAt': self._credits.last_run_at,
            'lastJobId': self._credits.last_job_id,
            'lastResult': self._credits.last_result,
            'lastSkipped': self._credits.last_skipped,
        }

    def rotate_state(self) -> dict[str, Any]:
        cfg = self.settings_store.auto_rotate()
        return {
            'enabled': cfg.enabled,
            'strategy': cfg.strategy,
            'intervalMinutes': cfg.interval_minutes,
            'target': cfg.target,
            'nextRunAt': self.next_rotate_at(),
            'lastRunAt': self._rotate.last_run_at,
            'lastJobId': self._rotate.last_job_id,
            'lastResult': self._rotate.last_result,
            'lastSkipped': self._rotate.last_skipped,
        }

    def state(self) -> dict[str, Any]:
        plan = self.plan()
        tasks: dict[str, Any] = {}
        for name in TASK_ORDER:
            schedule = plan.task(name)
            runtime = self._runtime[name]
            tasks[name] = {
                'enabled': schedule.enabled,
                'times': list(schedule.times),
                'nextRunAt': self.next_run_at(name),
                'lastRunAt': runtime.last_run_at,
                'lastJobId': runtime.last_job_id,
                'lastSkipped': runtime.last_skipped,
            }
        return {
            'running': self.running,
            'tasks': tasks,
            'rotate': self.rotate_state(),
            'credits': self.credits_state(),
        }

    # ── 循环 ─────────────────────────────────────────────
    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单轮异常不能让调度器静默死掉
                log.exception('调度循环异常，5 秒后重试')
                await asyncio.sleep(5)

    async def _tick(self) -> None:
        # 先清再算：上一轮执行/计算期间到来的热更新不能被下面的 clear 吞掉
        # （旧实现在算完超时后才 clear，导致设置变更可能丢一次唤醒）。
        self._wake.clear()
        now = self._now()
        if self._rotate_due(now):
            await self._run_rotate(now)
        if self._credits_due(now):
            await self._run_credits(now)

        pending = sorted(
            (item for item in self._pending.values() if item.next_at <= now),
            key=lambda item: item.next_at,
        )
        if pending:
            for item in pending:
                if self._stopping:
                    return
                if not self.plan().task(item.name).enabled:
                    self._pending.pop(item.key, None)
                    continue
                await self._run(item.name, item.key, slot=item.slot, attempt=item.attempt)
            return

        due = self._due(now)
        if due:
            for name, key in due:
                if self._stopping:
                    return
                await self._run(name, key)
            return

        plan = self.plan()
        upcoming = [
            moment
            for moment in (next_slot(plan.task(name).times, now) for name in plan.enabled_tasks())
            if moment is not None
        ]
        if self._rotate.next_at is not None:
            upcoming.append(self._rotate.next_at)
        if self._credits.next_at is not None:
            upcoming.append(self._credits.next_at)
        upcoming.extend(item.next_at for item in self._pending.values())
        if upcoming:
            timeout = min(MAX_SLEEP_SEC, max(1.0, (min(upcoming) - now).total_seconds()))
        else:
            timeout = MAX_SLEEP_SEC
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    def _due(self, now: datetime) -> list[tuple[str, str]]:
        plan = self.plan()
        due: list[tuple[str, str]] = []
        for name in TASK_ORDER:
            schedule = plan.task(name)
            if not schedule.enabled or not schedule.times:
                continue
            slot = latest_slot(schedule.times, now)
            if slot is None:
                continue
            key = slot_key(name, slot)
            runtime = self._runtime[name]
            if runtime.last_slot == key:
                continue
            if (now - slot).total_seconds() > CATCH_UP_SEC:
                # 太久以前的槽：标记作废，不补跑
                runtime.last_slot = key
                continue
            due.append((name, key))
        return due

    def _prime_slots(self, now: datetime) -> None:
        """热更新用：把今天已过的槽记成「已处理」，避免改设置就触发补跑。"""
        plan = self.plan()
        for name in TASK_ORDER:
            schedule = plan.task(name)
            slot = latest_slot(schedule.times, now) if schedule.enabled else None
            if slot is not None:
                self._runtime[name].last_slot = slot_key(name, slot)

    def _plan_startup(self, now: datetime) -> None:
        """启动补跑：每任务最多补「最近一个未完成槽」，且必须在 6 小时内。

        - 已完成（done/failed/skipped）的槽不重跑；
        - 更早的未完成槽直接标 skipped（不做历史全量重放）；
        - 最近一个未完成槽若在窗口内，排一个立即执行的待办；超出窗口标 skipped。
        """
        plan = self.plan()
        day = now.date().isoformat()
        for name in TASK_ORDER:
            schedule = plan.task(name)
            if not schedule.enabled or not schedule.times:
                continue
            slots = sorted(
                moment for moment in (_at(item, now) for item in schedule.times) if moment <= now
            )
            if not slots:
                continue
            records = {
                record['slot_time']: record for record in self.run_store.list_day(name, day)
            }
            incomplete = [
                slot
                for slot in slots
                if records.get(slot_time(slot), {}).get('status') not in COMPLETE_STATUSES
            ]
            latest = slots[-1]
            self._runtime[name].last_slot = slot_key(name, latest)
            if not incomplete:
                continue
            target = incomplete[-1]
            for older in incomplete[:-1]:
                self.run_store.upsert(
                    name, older, STATUS_SKIPPED, last_error='superseded_by_newer_slot'
                )
                log.info('启动补跑：%s 更早的槽 %s 标记跳过', name, slot_key(name, older))
            if (now - target).total_seconds() <= CATCH_UP_WINDOW_SEC:
                key = slot_key(name, target)
                self._pending[key] = PendingRun(name, target, key, 0, now)
                self._runtime[name].last_slot = key
                log.info('启动补跑：%s 补跑最近未完成槽 %s', name, key)
            else:
                self.run_store.upsert(
                    name, target, STATUS_SKIPPED, last_error='catch_up_expired'
                )
                log.info('启动补跑：%s 的槽 %s 超过 6 小时，跳过', name, slot_key(name, target))

    async def _run(
        self,
        name: str,
        key: str | None = None,
        *,
        slot: datetime | None = None,
        attempt: int = 0,
    ) -> None:
        runtime = self._runtime[name]
        if slot is None:  # 直接调用（测试/手动）时按当前时刻补算槽键，保证幂等
            slot = latest_slot(self.plan().task(name).times, self._now())
            key = slot_key(name, slot) if slot is not None else None
        elif key is None:
            key = slot_key(name, slot)
        if key is not None:
            runtime.last_slot = key
            self._pending.pop(key, None)
        runtime.last_run_at = now_iso()
        if slot is not None:
            self.run_store.upsert(name, slot, STATUS_RUNNING, attempts=attempt)

        try:
            job_id, created = self.tasks.submit(name)
        except Exception as exc:  # noqa: BLE001 - 提交失败只影响本轮
            runtime.last_skipped = f'submit_error:{type(exc).__name__}'
            log.warning('调度任务 %s 提交失败：%s', name, type(exc).__name__)
            self._record_failure(
                name, slot, key, attempt, f'提交失败：{type(exc).__name__}', runtime
            )
            return
        if job_id is None:
            runtime.last_skipped = 'no_account'
            log.info('调度任务 %s 跳过：没有可处理账号', name)
            if slot is not None:
                self.run_store.upsert(
                    name, slot, STATUS_SKIPPED, attempts=attempt, last_error='no_account'
                )
            return
        runtime.last_job_id = job_id
        if not created:
            runtime.last_skipped = 'already_running'
            log.info('调度任务 %s 已在执行（%s），本轮跳过', name, job_id)
            if slot is not None:
                self.run_store.upsert(
                    name, slot, STATUS_SKIPPED, attempts=attempt, last_error='already_running'
                )
            return
        runtime.last_skipped = None
        finished = await self.jobs.wait(job_id, timeout=self.job_timeout)
        job = self.jobs.get(job_id) if finished and hasattr(self.jobs, 'get') else None
        status = str(job.get('status') or '') if isinstance(job, dict) else ''
        if not finished:
            self._record_failure(
                name,
                slot,
                key,
                attempt,
                f'超过 {int(self.job_timeout)}s 未结束（job={job_id}）',
                runtime,
            )
            return
        if status in ('', 'done'):
            if slot is not None:
                self.run_store.upsert(name, slot, STATUS_DONE, attempts=attempt)
            log.info('调度任务 %s 结束（job=%s）', name, job_id)
            return
        error = job.get('error') if isinstance(job, dict) else None
        message = ''
        if isinstance(error, dict):
            message = str(error.get('message') or error.get('code') or '')
        self._record_failure(
            name, slot, key, attempt, message or f'任务状态 {status}', runtime
        )

    def _record_failure(
        self,
        name: str,
        slot: datetime | None,
        key: str | None,
        attempt: int,
        message: str,
        runtime: TaskRuntime,
    ) -> None:
        """失败落库 + 排重试（5/10/20 分钟，最多 3 次）。"""
        if slot is None or key is None:
            runtime.last_skipped = 'failed'
            return
        if attempt < MAX_RETRIES:
            delay = RETRY_DELAYS_MIN[attempt]
            next_at = self._now() + timedelta(minutes=delay)
            self.run_store.upsert(
                name, slot, STATUS_RETRYING, attempts=attempt + 1, last_error=message
            )
            self._pending[key] = PendingRun(name, slot, key, attempt + 1, next_at)
            runtime.last_skipped = f'retry_in_{delay}m'
            log.warning(
                '调度任务 %s 失败（%s），%s 分钟后重试（第 %s/%s 次）',
                name,
                message,
                delay,
                attempt + 1,
                MAX_RETRIES,
            )
            return
        self.run_store.upsert(name, slot, STATUS_FAILED, attempts=attempt, last_error=message)
        self._pending.pop(key, None)
        runtime.last_skipped = 'failed'
        log.warning('调度任务 %s 失败且重试耗尽：%s', name, message)

    # ── 自动刷新积分 ─────────────────────────────────────
    def _schedule_credits(self, now: datetime) -> None:
        """按当前设置排下一轮；启动/热更新/改周期都从 now 起等一个完整间隔。"""
        minutes = self.settings_store.credits_auto_refresh_minutes()
        self._credits.minutes = minutes
        if minutes <= 0:
            self._credits.next_at = None
            return
        self._credits.next_at = now + timedelta(minutes=minutes)

    def _credits_due(self, now: datetime) -> bool:
        if self.settings_store.credits_auto_refresh_minutes() <= 0:
            return False
        return self._credits.next_at is not None and now >= self._credits.next_at

    async def _run_credits(self, now: datetime) -> None:
        runtime = self._credits
        minutes = self.settings_store.credits_auto_refresh_minutes()
        # 先排下一轮：任务再久也不会在同一刻重入
        runtime.next_at = now + timedelta(minutes=minutes) if minutes > 0 else None
        runtime.last_run_at = now_iso()
        runtime.last_result = None
        try:
            job_id, created = self.tasks.submit_credits_refresh('scheduler')
        except Exception as exc:  # noqa: BLE001 - 提交失败只影响本轮
            runtime.last_skipped = f'submit_error:{type(exc).__name__}'
            log.warning('自动积分刷新提交失败：%s', type(exc).__name__)
            return
        if job_id is None:
            runtime.last_skipped = 'no_account'
            log.info('自动积分刷新跳过：没有 active 账号')
            return
        runtime.last_job_id = job_id
        if not created:
            # 手动全量刷新正在跑：本轮跳过，不排队、不等待
            runtime.last_skipped = 'already_running'
            log.info('自动积分刷新跳过：已有全量刷新任务（%s）', job_id)
            return
        runtime.last_skipped = None
        finished = await self.jobs.wait(job_id, timeout=self.job_timeout)
        job = self.jobs.get(job_id) if finished and hasattr(self.jobs, 'get') else None
        if job is not None:
            runtime.last_result = (
                job.get('result')
                if job.get('status') == 'done'
                else {'status': job.get('status'), 'error': job.get('error')}
            )
            log.info('自动积分刷新结束（job=%s status=%s）', job_id, job.get('status'))
        elif not finished:
            log.warning('自动积分刷新超过 %ss 未结束（job=%s）', int(self.job_timeout), job_id)

    # ── 自动轮换 ─────────────────────────────────────────
    def _schedule_rotate(self, now: datetime) -> None:
        """按当前配置排下一轮（启动/热更新都从 now 起等一个完整间隔）。"""
        cfg = self.settings_store.auto_rotate()
        self._rotate.config = cfg
        if not cfg.enabled:
            self._rotate.next_at = None
            return
        self._rotate.next_at = now + timedelta(minutes=cfg.interval_minutes)

    def _rotate_due(self, now: datetime) -> bool:
        cfg = self.settings_store.auto_rotate()
        if not cfg.enabled or self._rotate.next_at is None:
            return False
        return now >= self._rotate.next_at

    async def _run_rotate(self, now: datetime) -> None:
        runtime = self._rotate
        cfg = self.settings_store.auto_rotate()
        # 先排下一轮：任务再久也不会在同一刻重入
        runtime.next_at = now + timedelta(minutes=cfg.interval_minutes)
        runtime.last_run_at = now_iso()
        runtime.last_result = None
        try:
            job_id, created = self.tasks.submit_rotate('scheduler')
        except Exception as exc:  # noqa: BLE001 - 提交失败只影响本轮
            runtime.last_skipped = f'submit_error:{type(exc).__name__}'
            log.warning('轮换任务提交失败：%s', type(exc).__name__)
            return
        if job_id is None:
            runtime.last_skipped = 'not_available'
            return
        runtime.last_job_id = job_id
        if not created:
            runtime.last_skipped = 'already_running'
            log.info('轮换任务已在执行（%s），本轮跳过', job_id)
            return
        runtime.last_skipped = None
        finished = await self.jobs.wait(job_id, timeout=self.job_timeout)
        job = self.jobs.get(job_id) if finished else None
        if job is not None:
            runtime.last_result = (
                job.get('result') if job.get('status') == 'done'
                else {'status': job.get('status'), 'error': job.get('error')}
            )
            log.info('轮换任务结束（job=%s status=%s）', job_id, job.get('status'))
        else:
            log.warning('轮换任务超过 %ss 未结束（job=%s）', int(self.job_timeout), job_id)

    # ── 设置热更新 ───────────────────────────────────────
    def _on_settings_changed(self, _snapshot: dict[str, Any]) -> None:
        now = self._now()
        previous = self._rotate.config
        cfg = self.settings_store.auto_rotate()
        self._prime_slots(now)
        if cfg != previous:
            self._schedule_rotate(now)
            log.info('轮换配置已热更新：%s（间隔 %s 分钟）',
                     '开启' if cfg.enabled else '关闭', cfg.interval_minutes)
        credits_minutes = self.settings_store.credits_auto_refresh_minutes()
        if credits_minutes != self._credits.minutes:
            self._schedule_credits(now)
            log.info('自动积分刷新已热更新：%s（间隔 %s 分钟）',
                     '开启' if credits_minutes > 0 else '关闭', credits_minutes)
        self._wake.set()
        log.info('调度配置已热更新：%s', self._describe_plan())

    def _describe_plan(self) -> str:
        plan = self.plan()
        parts = []
        for name in TASK_ORDER:
            schedule = plan.task(name)
            if schedule.enabled:
                parts.append(f'{name}@{",".join(schedule.times)}')
        cfg = self.settings_store.auto_rotate()
        if cfg.enabled:
            parts.append(f'rotate@{cfg.interval_minutes}min({cfg.strategy})')
        minutes = self.settings_store.credits_auto_refresh_minutes()
        if minutes > 0:
            parts.append(f'credits-refresh@{minutes}min')
        return '、'.join(parts) or '全部关闭'
