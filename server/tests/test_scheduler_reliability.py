"""调度可靠性：启动补跑窗口、失败退避重试、落库、重启不重复、唤醒竞态。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from ofa.scheduler import Scheduler
from ofa.scheduler_runs import SchedulerRunStore


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **kwargs) -> None:
        self.moment = self.moment + timedelta(**kwargs)


class FakeTasks:
    def __init__(self, job_id: str | None = 'job_sched', created: bool = True) -> None:
        self.job_id = job_id
        self.created = created
        self.submitted: list[str] = []

    def submit(self, name: str, account_id: str | None = None):
        self.submitted.append(name)
        return self.job_id, self.created


class FakeJobs:
    """wait 总是返回已完成；get 按第 n 次调用返回预设状态。"""

    def __init__(self, statuses: list[str] | None = None) -> None:
        self.statuses = list(statuses or ['done'])
        self.calls = 0
        self.waited: list[str] = []

    async def wait(self, job_id: str, timeout: float | None = None) -> bool:
        self.calls += 1
        self.waited.append(job_id)
        return True

    def get(self, job_id: str) -> dict:
        index = min(self.calls - 1, len(self.statuses) - 1)
        status = self.statuses[index]
        error = {'code': 'upstream_error', 'message': '模拟失败'} if status == 'error' else None
        return {'id': job_id, 'status': status, 'error': error}


def configure(runtime, times=('09:00',), keepalive: bool = False) -> None:
    runtime.settings_store.update(
        {
            'scheduler': {
                'checkin': {'enabled': True, 'times': list(times)},
                'keepalive': {'enabled': keepalive, 'times': ['22:00']},
                'active': {'enabled': False, 'times': ['10:00']},
            }
        }
    )


def make(runtime, clock: Clock, tasks=None, jobs=None) -> Scheduler:
    return Scheduler(
        tasks or FakeTasks(),
        runtime.settings_store,
        jobs or FakeJobs(),
        now_fn=clock,
        run_store=SchedulerRunStore(runtime.db),
    )


def run_row(runtime, name: str, at: datetime) -> dict | None:
    return SchedulerRunStore(runtime.db).get(name, at)


async def test_restart_catches_up_only_latest_incomplete_slot(runtime) -> None:
    configure(runtime, times=('09:00', '12:00', '14:00'))
    clock = Clock(datetime(2026, 11, 26, 15, 0, 0))
    tasks = FakeTasks()
    scheduler = make(runtime, clock, tasks)
    try:
        scheduler._plan_startup(clock())
        assert list(scheduler._pending) == ['checkin@2026-11-26T14:00:00']
        # 更早的未完成槽标 skipped，不补跑
        for at in (datetime(2026, 11, 26, 9, 0), datetime(2026, 11, 26, 12, 0)):
            row = run_row(runtime, 'checkin', at)
            assert row['status'] == 'skipped'
            assert row['last_error'] == 'superseded_by_newer_slot'

        await scheduler._tick()
        assert tasks.submitted == ['checkin']
        row = run_row(runtime, 'checkin', datetime(2026, 11, 26, 14, 0))
        assert row['status'] == 'done'
        assert scheduler._pending == {}
    finally:
        scheduler.close()


async def test_catch_up_window_includes_exactly_six_hours(runtime) -> None:
    configure(runtime)
    clock = Clock(datetime(2026, 11, 26, 15, 0, 0))  # 09:00 整 6 小时
    tasks = FakeTasks()
    scheduler = make(runtime, clock, tasks)
    try:
        scheduler._plan_startup(clock())
        assert 'checkin@2026-11-26T09:00:00' in scheduler._pending
        await scheduler._tick()
        assert tasks.submitted == ['checkin']
    finally:
        scheduler.close()


async def test_catch_up_beyond_six_hours_marks_skipped(runtime) -> None:
    configure(runtime)
    clock = Clock(datetime(2026, 11, 26, 15, 0, 1))  # 6 小时零 1 秒
    tasks = FakeTasks()
    scheduler = make(runtime, clock, tasks)
    try:
        scheduler._plan_startup(clock())
        assert scheduler._pending == {}
        row = run_row(runtime, 'checkin', datetime(2026, 11, 26, 9, 0))
        assert row['status'] == 'skipped'
        assert row['last_error'] == 'catch_up_expired'
        assert tasks.submitted == []
    finally:
        scheduler.close()


async def test_failure_retries_after_five_minutes_then_succeeds(runtime) -> None:
    configure(runtime)
    clock = Clock(datetime(2026, 11, 26, 9, 0, 5))
    tasks = FakeTasks()
    jobs = FakeJobs(['error', 'done'])
    scheduler = make(runtime, clock, tasks, jobs)
    try:
        scheduler._plan_startup(clock())
        await scheduler._tick()
        assert tasks.submitted == ['checkin']
        row = run_row(runtime, 'checkin', datetime(2026, 11, 26, 9, 0))
        assert row['status'] == 'retrying'
        assert row['attempts'] == 1
        pending = scheduler._pending['checkin@2026-11-26T09:00:00']
        assert pending.next_at == datetime(2026, 11, 26, 9, 5, 5)

        clock.moment = pending.next_at
        await scheduler._tick()
        assert tasks.submitted == ['checkin', 'checkin']
        row = run_row(runtime, 'checkin', datetime(2026, 11, 26, 9, 0))
        assert row['status'] == 'done'
        assert row['attempts'] == 1
        assert scheduler._pending == {}
    finally:
        scheduler.close()


async def test_three_retries_then_failed_without_more_attempts(runtime) -> None:
    configure(runtime)
    clock = Clock(datetime(2026, 11, 26, 9, 0, 5))
    tasks = FakeTasks()
    jobs = FakeJobs(['error'])
    scheduler = make(runtime, clock, tasks, jobs)
    try:
        scheduler._plan_startup(clock())
        await scheduler._tick()  # 首跑失败 → 5 分钟后重试（attempts=1）
        slot = datetime(2026, 11, 26, 9, 0)
        row = run_row(runtime, 'checkin', slot)
        assert row['status'] == 'retrying'
        assert row['attempts'] == 1

        for index, delay in enumerate((5, 10, 20), start=1):
            pending = next(iter(scheduler._pending.values()))
            assert pending.next_at == clock.moment + timedelta(minutes=delay)
            clock.moment = pending.next_at
            await scheduler._tick()
            row = run_row(runtime, 'checkin', slot)
            if index < 3:
                assert row['status'] == 'retrying'
                assert row['attempts'] == index + 1
            else:
                assert row['status'] == 'failed'
                assert row['attempts'] == 3

        row = run_row(runtime, 'checkin', slot)
        assert row['status'] == 'failed'
        assert row['attempts'] == 3
        assert scheduler._pending == {}
        assert len(tasks.submitted) == 4  # 首跑 + 3 次重试
    finally:
        scheduler.close()


async def test_restart_does_not_repeat_completed_slot(runtime) -> None:
    configure(runtime)
    clock = Clock(datetime(2026, 11, 26, 9, 0, 5))
    first_tasks = FakeTasks()
    first = make(runtime, clock, first_tasks)
    try:
        first._plan_startup(clock())
        await first._tick()
        assert first_tasks.submitted == ['checkin']
    finally:
        first.close()

    restarted_tasks = FakeTasks()
    second = make(runtime, clock, restarted_tasks)
    try:
        second._plan_startup(clock())
        assert second._pending == {}
        assert restarted_tasks.submitted == []
        assert run_row(runtime, 'checkin', datetime(2026, 11, 26, 9, 0))['status'] == 'done'
    finally:
        second.close()


async def test_retrying_slot_is_resumed_on_restart(runtime) -> None:
    configure(runtime)
    slot = datetime(2026, 11, 26, 9, 0)
    SchedulerRunStore(runtime.db).upsert('checkin', slot, 'retrying', attempts=2, last_error='boom')
    clock = Clock(datetime(2026, 11, 26, 9, 30, 0))
    tasks = FakeTasks()
    scheduler = make(runtime, clock, tasks)
    try:
        scheduler._plan_startup(clock())
        assert 'checkin@2026-11-26T09:00:00' in scheduler._pending
        await scheduler._tick()
        assert tasks.submitted == ['checkin']
        assert run_row(runtime, 'checkin', slot)['status'] == 'done'
    finally:
        scheduler.close()


async def test_wake_set_during_tick_is_not_swallowed(runtime) -> None:
    runtime.settings_store.update(
        {
            'scheduler': {
                'checkin': {'enabled': False, 'times': ['09:00']},
                'keepalive': {'enabled': False, 'times': ['22:00']},
                'active': {'enabled': False, 'times': ['10:00']},
            }
        }
    )
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    scheduler = make(runtime, clock)
    try:
        def due_during_tick(now):  # noqa: ANN001 - 模拟「计算期间发生热更新」
            scheduler.reload()
            return []

        scheduler._due = due_during_tick  # type: ignore[method-assign]
        # 旧实现在算完超时后 clear 会吞掉这次唤醒，导致这里睡满 900 秒超时。
        await asyncio.wait_for(scheduler._tick(), timeout=0.5)
    finally:
        scheduler.close()


async def test_no_account_slot_is_recorded_skipped(runtime) -> None:
    configure(runtime)
    clock = Clock(datetime(2026, 11, 26, 9, 0, 5))
    tasks = FakeTasks(job_id=None)
    scheduler = make(runtime, clock, tasks)
    try:
        scheduler._plan_startup(clock())
        await scheduler._tick()
        row = run_row(runtime, 'checkin', datetime(2026, 11, 26, 9, 0))
        assert row['status'] == 'skipped'
        assert row['last_error'] == 'no_account'
        assert scheduler._pending == {}
    finally:
        scheduler.close()
