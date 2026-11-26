"""活跃上报闸门：当前只有调度器内部入口，签到 API/CLI 绝不能顺带触发它。

`POST /v2/report` 会伪造 `chat_request_send` 事件，属风控敏感动作。本片约定：
- 不提供任何 API/CLI 直接触发 active 的入口；
- `POST /api/accounts/{id}/checkin` 与 `/api/accounts/checkin` 只签到；
- 调度器的 active 任务默认关闭，需显式在设置里开启。
"""
from __future__ import annotations

import asyncio
import time

from ofa.tencent.checkin import CheckinResult, CheckinStatus

TERMINAL = {'done', 'error', 'cancelled'}


async def wait_job(client, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = (await client.get(f'/api/jobs/{job_id}')).json()
        if last.get('status') in TERMINAL:
            return last
        await asyncio.sleep(0.01)
    raise AssertionError(f'任务未结束：{last}')


def stub_checkin_only(monkeypatch, runtime, report_calls: list[str]) -> None:
    async def ok_checkin(variant, secrets):
        return CheckinResult('ok', '签到成功')

    async def no_status(variant, secrets):
        return CheckinStatus(False, message='状态查询失败')

    async def forbidden_report(variant, secrets):
        report_calls.append('active')
        raise AssertionError('签到不应触发活跃上报')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'cached': False, 'error': None}

    monkeypatch.setattr(runtime.checkin.client, 'checkin_status', no_status)
    monkeypatch.setattr(runtime.checkin.client, 'daily_checkin', ok_checkin)
    monkeypatch.setattr(runtime.checkin.client, 'report_activity', forbidden_report)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)


async def test_single_checkin_api_does_not_report_activity(
    client, runtime, seed_account, monkeypatch
) -> None:
    account = seed_account()
    report_calls: list[str] = []
    stub_checkin_only(monkeypatch, runtime, report_calls)

    response = await client.post(f"/api/accounts/{account['id']}/checkin")
    assert response.status_code == 202
    job = await wait_job(client, response.json()['jobId'])

    assert job['status'] == 'done'
    assert report_calls == []
    entry = job['result']['accounts'][0]
    assert entry['checkin']['status'] == 'ok'
    assert entry['active'] is None
    logs = (await client.get(f"/api/checkin/logs?accountId={account['id']}")).json()['logs']
    assert logs and all(item['kind'] != 'active' for item in logs)


async def test_checkin_all_api_does_not_report_activity(
    client, runtime, seed_account, monkeypatch
) -> None:
    seed_account(uid='u-11111111')
    seed_account(uid='u-22222222')
    report_calls: list[str] = []
    stub_checkin_only(monkeypatch, runtime, report_calls)

    response = await client.post('/api/accounts/checkin')
    job = await wait_job(client, response.json()['jobId'])

    assert job['result']['total'] == 2
    assert report_calls == []
    assert all(entry['active'] is None for entry in job['result']['accounts'])


def test_no_public_active_trigger(settings) -> None:
    from ofa.main import create_app

    spec = create_app(settings).openapi()
    assert not [path for path in spec['paths'] if 'active' in path.lower()]


def test_scheduler_active_defaults_to_disabled(runtime) -> None:
    plan = runtime.scheduler.plan()
    assert plan.active.enabled is False
    # 调度器内部仍保留提交入口（仅由定时循环使用）
    assert hasattr(runtime.tasks, 'submit_active')
