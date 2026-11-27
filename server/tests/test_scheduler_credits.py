"""自动刷新积分：默认关闭、首次等满间隔、到点提交、热更新、手动任务让路、重启重置。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from ofa.scheduler import Scheduler


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


class FakeTasks:
    def __init__(self, job_id: str | None = 'job_credits', created: bool = True) -> None:
        self.job_id = job_id
        self.created = created
        self.submitted: list[str] = []

    def submit_credits_refresh(self, source: str = 'manual'):
        self.submitted.append(source)
        return self.job_id, self.created


DONE_JOB = {
    'id': 'job_credits',
    'type': 'credits.refresh',
    'status': 'done',
    'progress': 2,
    'total': 2,
    'message': '完成',
    'result': {'accounts': [{'accountId': 'a'}, {'accountId': 'b'}], 'ok': 1, 'failed': 1, 'total': 2},
    'error': None,
}


class FakeJobs:
    def __init__(self, job: dict | None = None) -> None:
        self.job = job or DONE_JOB
        self.waited: list[str] = []

    async def wait(self, job_id: str, timeout: float | None = None) -> bool:
        self.waited.append(job_id)
        return True

    def get(self, job_id: str):
        return self.job


def disable_scheduled_tasks(runtime) -> None:
    runtime.settings_store.update(
        {
            'scheduler': {
                'checkin': {'enabled': False, 'times': ['09:00']},
                'keepalive': {'enabled': False, 'times': ['22:00']},
                'active': {'enabled': False, 'times': ['10:00']},
            }
        }
    )


def set_minutes(runtime, minutes: int) -> None:
    runtime.settings_store.update({'credits': {'autoRefreshMinutes': minutes}})


def make(runtime, clock: Clock, tasks=None, jobs=None) -> Scheduler:
    return Scheduler(
        tasks or FakeTasks(),
        runtime.settings_store,
        jobs or FakeJobs(),
        now_fn=clock,
    )


def test_credits_disabled_by_default(runtime) -> None:
    disable_scheduled_tasks(runtime)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    scheduler = make(runtime, clock)
    try:
        scheduler._schedule_credits(clock())
        state = scheduler.credits_state()
        assert state['enabled'] is False
        assert state['intervalMinutes'] == 0
        assert state['nextRunAt'] is None
        assert scheduler._credits_due(clock() + timedelta(days=1)) is False
    finally:
        scheduler.close()


async def test_start_waits_one_full_interval(runtime) -> None:
    disable_scheduled_tasks(runtime)
    set_minutes(runtime, 30)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    tasks = FakeTasks()
    scheduler = make(runtime, clock, tasks)
    try:
        await scheduler.start()
        state = scheduler.credits_state()
        assert state['enabled'] is True
        assert state['intervalMinutes'] == 30
        # 启动不立即跑，下一次是 now + 30 分钟
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 10, 30)
        assert tasks.submitted == []
        await scheduler.stop()
    finally:
        scheduler.close()


async def test_due_runs_job_and_records_result(runtime) -> None:
    disable_scheduled_tasks(runtime)
    set_minutes(runtime, 30)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    tasks = FakeTasks()
    jobs = FakeJobs()
    scheduler = make(runtime, clock, tasks, jobs)
    try:
        scheduler._schedule_credits(clock())
        assert scheduler._credits_due(clock() + timedelta(minutes=29)) is False
        due = clock() + timedelta(minutes=30)
        assert scheduler._credits_due(due) is True
        await scheduler._run_credits(due)
        assert tasks.submitted == ['scheduler']
        assert jobs.waited == ['job_credits']
        state = scheduler.credits_state()
        assert state['lastJobId'] == 'job_credits'
        assert state['lastResult']['ok'] == 1
        assert state['lastSkipped'] is None
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 11, 0)
    finally:
        scheduler.close()


async def test_manual_refresh_running_skips_round(runtime) -> None:
    disable_scheduled_tasks(runtime)
    set_minutes(runtime, 30)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    tasks = FakeTasks(created=False)  # dedupe 命中：手动全量刷新正在跑
    jobs = FakeJobs()
    scheduler = make(runtime, clock, tasks, jobs)
    try:
        scheduler._schedule_credits(clock())
        await scheduler._run_credits(clock() + timedelta(minutes=30))
        assert tasks.submitted == ['scheduler']
        assert jobs.waited == []  # 不等待手动任务
        assert scheduler.credits_state()['lastSkipped'] == 'already_running'
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 11, 0)
    finally:
        scheduler.close()


async def test_hot_update_interval_resets_countdown(runtime) -> None:
    disable_scheduled_tasks(runtime)
    set_minutes(runtime, 30)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    scheduler = make(runtime, clock)
    try:
        await scheduler.start()
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 10, 30)

        clock.moment = datetime(2026, 11, 26, 10, 5, 0)
        set_minutes(runtime, 10)
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 10, 15)

        # 与积分周期无关的设置变更不得重置计时
        clock.moment = datetime(2026, 11, 26, 10, 6, 0)
        runtime.settings_store.update({'credits': {'cacheTtlSec': 30}})
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 10, 15)
        await scheduler.stop()
    finally:
        scheduler.close()


async def test_restart_resets_timer(runtime) -> None:
    disable_scheduled_tasks(runtime)
    set_minutes(runtime, 30)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    tasks = FakeTasks()

    first = make(runtime, clock, tasks)
    try:
        await first.start()
        assert first._credits.next_at == datetime(2026, 11, 26, 10, 30)
        await first.stop()
    finally:
        first.close()

    clock.moment = datetime(2026, 11, 26, 10, 20, 0)
    second = make(runtime, clock, tasks)
    try:
        await second.start()
        # 重启不继承旧计时：从现在起再等一个完整间隔
        assert second._credits.next_at == datetime(2026, 11, 26, 10, 50)
        assert tasks.submitted == []
        await second.stop()
    finally:
        second.close()


async def test_no_active_accounts_skips_without_job(runtime) -> None:
    disable_scheduled_tasks(runtime)
    set_minutes(runtime, 10)
    clock = Clock(datetime(2026, 11, 26, 10, 0, 0))
    tasks = FakeTasks(job_id=None)  # TaskService 在无 active 账号时返回 None
    scheduler = make(runtime, clock, tasks)
    try:
        scheduler._schedule_credits(clock())
        await scheduler._run_credits(clock() + timedelta(minutes=10))
        assert scheduler.credits_state()['lastSkipped'] == 'no_account'
        assert scheduler._credits.next_at == datetime(2026, 11, 26, 10, 20)
    finally:
        scheduler.close()


async def test_runner_continues_after_single_account_failure(runtime, seed_account, monkeypatch) -> None:
    first = seed_account(uid='u-11111111')
    second = seed_account(uid='u-22222222')
    calls: list[tuple[str, bool, str]] = []

    async def fake_refresh(account_id, *, force=False, reason='billing'):
        calls.append((account_id, force, reason))
        if account_id == first['id']:
            return {'accountId': account_id, 'ok': False, 'error': {'code': 'upstream_error', 'message': 'boom'}}
        return {'accountId': account_id, 'ok': True, 'remaining': 10, 'error': None}

    monkeypatch.setattr(runtime.credits, 'refresh', fake_refresh)
    job_id, created = runtime.tasks.submit_credits_refresh('scheduler')
    assert created is True and job_id is not None
    assert await runtime.jobs.wait(job_id, timeout=2)

    job = runtime.jobs.get(job_id)
    assert job['status'] == 'done'
    assert job['type'] == 'credits.refresh'
    assert job['progress'] == 2
    result = job['result']
    assert (result['ok'], result['failed'], result['total']) == (1, 1, 2)
    assert [call[0] for call in calls] == [first['id'], second['id']]
    assert all(call[1] is True and call[2] == 'auto' for call in calls)


async def test_submit_credits_refresh_shares_manual_dedupe_key(runtime, seed_account) -> None:
    seed_account()
    gate = asyncio.Event()

    async def slow_runner(handle) -> dict:
        await gate.wait()
        return {'accounts': [], 'ok': 0, 'failed': 0, 'total': 0}

    manual_id, manual_created = runtime.jobs.submit(
        'credits.refresh', slow_runner, dedupe_key='credits.refresh:all', total=1
    )
    assert manual_created is True
    job_id, created = runtime.tasks.submit_credits_refresh('scheduler')
    assert (job_id, created) == (manual_id, False)
    gate.set()
    assert await runtime.jobs.wait(manual_id, timeout=2)
