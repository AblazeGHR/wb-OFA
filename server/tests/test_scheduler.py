"""调度器：时刻计算、热更新、启停、按槽执行、启动不补历史。"""
from __future__ import annotations

import asyncio
from datetime import datetime

from ofa.scheduler import Scheduler, latest_slot, next_slot, slot_key

NOW = datetime(2026, 11, 25, 10, 30, 0)


class FakeTasks:
    def __init__(self) -> None:
        self.submitted: list[str] = []
        self.job_id = 'job_fake'
        self.created = True

    def submit(self, name: str, account_id: str | None = None):
        self.submitted.append(name)
        return self.job_id, self.created


class FakeJobs:
    def __init__(self) -> None:
        self.waited: list[tuple[str, float | None]] = []

    async def wait(self, job_id: str, timeout: float | None = None) -> bool:
        self.waited.append((job_id, timeout))
        return True


def test_latest_and_next_slot_math() -> None:
    assert latest_slot(('09:00', '12:00'), NOW) == datetime(2026, 11, 25, 9, 0)
    assert next_slot(('09:00', '12:00'), NOW) == datetime(2026, 11, 25, 12, 0)
    assert next_slot(('09:00',), NOW) == datetime(2026, 11, 26, 9, 0)
    assert latest_slot((), NOW) is None
    assert next_slot((), NOW) is None
    assert slot_key('checkin', datetime(2026, 11, 25, 9, 0)) == 'checkin@2026-11-25T09:00:00'


def test_default_plan_and_hot_update(runtime) -> None:
    snapshot = runtime.settings_store.snapshot()
    assert snapshot['scheduler']['checkin'] == {'enabled': True, 'times': ['09:00']}
    assert snapshot['scheduler']['keepalive'] == {'enabled': True, 'times': ['22:00']}
    assert snapshot['scheduler']['active'] == {'enabled': False, 'times': ['10:00']}

    scheduler = runtime.scheduler
    assert scheduler.plan().checkin.enabled is True
    assert scheduler.next_run_at('active') is None  # 默认关闭

    runtime.settings_store.update(
        {'scheduler': {'checkin': {'enabled': False, 'times': ['07:30', '18:00']}}}
    )
    plan = scheduler.plan()
    assert plan.checkin.enabled is False
    assert plan.checkin.times == ('07:30', '18:00')
    assert scheduler.next_run_at('checkin') is None
    assert scheduler.wake_requested is True  # 订阅回调已唤醒循环
    state = scheduler.state()
    assert state['tasks']['checkin']['enabled'] is False
    assert state['tasks']['checkin']['times'] == ['07:30', '18:00']


def test_update_reschedules_next_run(runtime) -> None:
    scheduler = runtime.scheduler
    before = scheduler.next_run_at('checkin')
    runtime.settings_store.update({'scheduler': {'checkin': {'times': ['23:59']}}})
    after = scheduler.next_run_at('checkin')
    assert after is not None and after.endswith('23:59:00')
    assert after != before


async def test_start_and_stop(runtime) -> None:
    scheduler = runtime.scheduler
    await scheduler.start()
    assert scheduler.running is True
    await asyncio.sleep(0)
    await scheduler.stop()
    assert scheduler.running is False


async def test_due_slot_submits_and_waits_job(runtime) -> None:
    fake_tasks = FakeTasks()
    fake_jobs = FakeJobs()
    moment = datetime(2026, 11, 25, 9, 0, 30)  # 09:00 槽刚过 30 秒
    scheduler = Scheduler(fake_tasks, runtime.settings_store, fake_jobs, now_fn=lambda: moment)
    try:
        assert scheduler._due(moment) == [('checkin', 'checkin@2026-11-25T09:00:00')]
        await scheduler._run('checkin')
        assert fake_tasks.submitted == ['checkin']
        assert fake_jobs.waited and fake_jobs.waited[0][0] == 'job_fake'
        # 同一个槽只跑一次
        assert scheduler._due(moment) == []
        state = scheduler.state()['tasks']['checkin']
        assert state['lastJobId'] == 'job_fake'
        assert state['lastRunAt'] is not None
    finally:
        scheduler.close()


async def test_due_slot_skips_when_job_already_running(runtime) -> None:
    fake_tasks = FakeTasks()
    fake_tasks.created = False
    fake_jobs = FakeJobs()
    moment = datetime(2026, 11, 25, 9, 0, 10)
    scheduler = Scheduler(fake_tasks, runtime.settings_store, fake_jobs, now_fn=lambda: moment)
    try:
        await scheduler._run('checkin')
        assert fake_jobs.waited == []
        assert scheduler.state()['tasks']['checkin']['lastSkipped'] == 'already_running'
    finally:
        scheduler.close()


async def test_old_slot_is_discarded_not_caught_up(runtime) -> None:
    fake_tasks = FakeTasks()
    scheduler = Scheduler(fake_tasks, runtime.settings_store, FakeJobs(), now_fn=lambda: NOW)
    try:
        assert scheduler._due(datetime(2026, 11, 25, 15, 0)) == []  # 09:00 已过 6 小时
        assert scheduler._runtime['checkin'].last_slot == 'checkin@2026-11-25T09:00:00'
        assert fake_tasks.submitted == []
    finally:
        scheduler.close()


def test_prime_slots_prevents_startup_catch_up(runtime) -> None:
    fake_tasks = FakeTasks()
    scheduler = Scheduler(fake_tasks, runtime.settings_store, FakeJobs())
    try:
        scheduler._prime_slots(datetime(2026, 11, 25, 23, 30))
        assert scheduler._runtime['checkin'].last_slot == 'checkin@2026-11-25T09:00:00'
        assert scheduler._runtime['keepalive'].last_slot == 'keepalive@2026-11-25T22:00:00'
        # 已 prime 的槽不再触发
        assert scheduler._due(datetime(2026, 11, 25, 23, 30)) == []
        # 第二天同一时刻则重新到点
        assert scheduler._due(datetime(2026, 11, 26, 9, 0, 5)) != []
    finally:
        scheduler.close()
