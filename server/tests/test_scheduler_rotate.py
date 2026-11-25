"""调度器的自动轮换循环：启动等一个间隔、到点执行、热更新、与其它任务并存。"""
from __future__ import annotations

from datetime import datetime, timedelta

from ofa.ids import parse_iso
from ofa.scheduler import Scheduler

NOW = datetime(2026, 11, 26, 10, 0, 0)


class FakeTasks:
    def __init__(self, *, job_id: str | None = 'job_rotate', created: bool = True) -> None:
        self.job_id = job_id
        self.created = created
        self.submitted: list[tuple[str, str]] = []

    def submit_rotate(self, source: str = 'manual'):
        self.submitted.append(('rotate', source))
        return self.job_id, self.created


class FakeJobs:
    def __init__(self, job: dict | None = None) -> None:
        self.job = job
        self.waited: list[str] = []

    async def wait(self, job_id: str, timeout: float | None = None) -> bool:
        self.waited.append(job_id)
        return True

    def get(self, job_id: str):
        return self.job


DONE_JOB = {
    'id': 'job_rotate',
    'type': 'rotate.run',
    'status': 'done',
    'progress': 1,
    'total': 1,
    'message': '完成',
    'result': {'status': 'done', 'reason': 'switched', 'restartRequired': False},
    'error': None,
    'createdAt': '2026-11-26T10:30:00+08:00',
    'updatedAt': '2026-11-26T10:30:02+08:00',
}


def same_moment(raw: str | None, expected: datetime) -> bool:
    parsed = parse_iso(raw)
    return parsed is not None and parsed.replace(tzinfo=None) == expected


def make_scheduler(runtime, tasks=None, jobs=None, now=NOW) -> Scheduler:
    return Scheduler(
        tasks or FakeTasks(),
        runtime.settings_store,
        jobs or FakeJobs(DONE_JOB),
        now_fn=lambda: now,
    )


async def test_start_schedules_first_run_one_interval_later(runtime) -> None:
    runtime.settings_store.update({'autoRotate': {'enabled': True, 'intervalMinutes': 30}})
    scheduler = make_scheduler(runtime)
    try:
        await scheduler.start()
        state = scheduler.rotate_state()
        assert state['enabled'] is True
        assert same_moment(state['nextRunAt'], NOW + timedelta(minutes=30))
        assert scheduler._rotate_due(NOW) is False
    finally:
        await scheduler.stop()
        scheduler.close()


async def test_rotate_runs_when_due_and_records_result(runtime) -> None:
    runtime.settings_store.update({'autoRotate': {'enabled': True, 'intervalMinutes': 15}})
    tasks = FakeTasks()
    jobs = FakeJobs(DONE_JOB)
    scheduler = make_scheduler(runtime, tasks, jobs)
    try:
        scheduler._schedule_rotate(NOW)
        later = NOW + timedelta(minutes=16)
        assert scheduler._rotate_due(later) is True
        await scheduler._run_rotate(later)
        assert tasks.submitted == [('rotate', 'scheduler')]
        assert jobs.waited == ['job_rotate']
        state = scheduler.rotate_state()
        assert state['lastResult']['status'] == 'done'
        assert same_moment(state['nextRunAt'], later + timedelta(minutes=15))
        assert state['lastSkipped'] is None
    finally:
        scheduler.close()


async def test_rotate_skips_when_job_already_running(runtime) -> None:
    runtime.settings_store.update({'autoRotate': {'enabled': True}})
    tasks = FakeTasks(created=False)
    jobs = FakeJobs(DONE_JOB)
    scheduler = make_scheduler(runtime, tasks, jobs)
    try:
        scheduler._schedule_rotate(NOW)
        await scheduler._run_rotate(NOW + timedelta(minutes=31))
        assert jobs.waited == []
        assert scheduler.rotate_state()['lastSkipped'] == 'already_running'
    finally:
        scheduler.close()


async def test_hot_update_reschedules_and_disable_clears(runtime) -> None:
    scheduler = make_scheduler(runtime)
    try:
        runtime.settings_store.update({'autoRotate': {'enabled': True, 'intervalMinutes': 10}})
        first = scheduler.rotate_state()['nextRunAt']
        assert same_moment(first, NOW + timedelta(minutes=10))

        runtime.settings_store.update({'autoRotate': {'intervalMinutes': 60}})
        second = scheduler.rotate_state()['nextRunAt']
        assert same_moment(second, NOW + timedelta(minutes=60))

        runtime.settings_store.update({'autoRotate': {'enabled': False}})
        assert scheduler.rotate_state()['nextRunAt'] is None
        assert scheduler._rotate_due(NOW + timedelta(days=1)) is False
    finally:
        scheduler.close()


async def test_unrelated_settings_do_not_reset_timer(runtime) -> None:
    runtime.settings_store.update({'autoRotate': {'enabled': True, 'intervalMinutes': 20}})
    scheduler = make_scheduler(runtime)
    try:
        scheduler._schedule_rotate(NOW)  # 等价于 start() 时的首次排程
        planned = scheduler.rotate_state()['nextRunAt']
        assert planned is not None
        runtime.settings_store.update({'credits': {'cacheTtlSec': 30}})
        assert scheduler.rotate_state()['nextRunAt'] == planned
    finally:
        scheduler.close()


async def test_state_contains_rotate_section(runtime) -> None:
    scheduler = make_scheduler(runtime)
    try:
        state = scheduler.state()
        assert 'rotate' in state
        assert state['rotate']['strategy'] == 'soonest'
        assert state['rotate']['intervalMinutes'] == 30
        assert state['rotate']['target'] == 'cli'
    finally:
        scheduler.close()
