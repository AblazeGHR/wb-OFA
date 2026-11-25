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
from .settings_store import AutoRotateConfig, SchedulerConfig, SettingsStore, TASK_NAMES
from .tasks import TaskService

log = logging.getLogger(__name__)

# 单次睡眠上限：即便没有任务也要周期性醒来重算（时钟跳变、系统休眠）
MAX_SLEEP_SEC = 900.0
# 启动/唤醒时只执行「刚刚过去这么久」的槽，更早的直接作废
CATCH_UP_SEC = 120.0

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
        self._prime_slots(now)
        self._schedule_rotate(now)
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
        return {'running': self.running, 'tasks': tasks, 'rotate': self.rotate_state()}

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
        now = self._now()
        if self._rotate_due(now):
            await self._run_rotate(now)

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
        if upcoming:
            timeout = min(MAX_SLEEP_SEC, max(1.0, (min(upcoming) - now).total_seconds()))
        else:
            timeout = MAX_SLEEP_SEC
        self._wake.clear()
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
        plan = self.plan()
        for name in TASK_ORDER:
            schedule = plan.task(name)
            slot = latest_slot(schedule.times, now) if schedule.enabled else None
            if slot is not None:
                self._runtime[name].last_slot = slot_key(name, slot)

    async def _run(self, name: str, key: str | None = None) -> None:
        runtime = self._runtime[name]
        if key is None:  # 直接调用（测试/手动）时按当前时刻补算槽键，保证幂等
            slot = latest_slot(self.plan().task(name).times, self._now())
            key = slot_key(name, slot) if slot is not None else None
        if key is not None:
            runtime.last_slot = key
        runtime.last_run_at = now_iso()
        try:
            job_id, created = self.tasks.submit(name)
        except Exception as exc:  # noqa: BLE001 - 提交失败只影响本轮
            runtime.last_skipped = f'submit_error:{type(exc).__name__}'
            log.warning('调度任务 %s 提交失败：%s', name, type(exc).__name__)
            return
        if job_id is None:
            runtime.last_skipped = 'no_account'
            log.info('调度任务 %s 跳过：没有可处理账号', name)
            return
        runtime.last_job_id = job_id
        if not created:
            runtime.last_skipped = 'already_running'
            log.info('调度任务 %s 已在执行（%s），本轮跳过', name, job_id)
            return
        runtime.last_skipped = None
        finished = await self.jobs.wait(job_id, timeout=self.job_timeout)
        if not finished:
            log.warning('调度任务 %s 超过 %ss 未结束（job=%s）', name, int(self.job_timeout), job_id)
        else:
            log.info('调度任务 %s 结束（job=%s）', name, job_id)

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
        return '、'.join(parts) or '全部关闭'
