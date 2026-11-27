"""签到/设置 API：202+jobId、去重、日志、设置校验与热生效。"""
from __future__ import annotations

import asyncio
import time

import pytest

from ofa.ids import iso_after
from ofa.tencent.checkin import ActivityResult, CheckinResult, CheckinStatus, GrowthState

FAR_FUTURE = iso_after(30 * 86400)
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


def stub_actions(monkeypatch, runtime, *, checkin=None, report=None, growth=None):
    if checkin is not None:
        # 签到前置状态查询默认失败 → 仍走 POST（测试不发真实网络请求）
        async def failing_status(variant, secrets):
            return CheckinStatus(False, message='状态查询失败')

        monkeypatch.setattr(runtime.checkin.client, 'checkin_status', failing_status)
        monkeypatch.setattr(runtime.checkin.client, 'daily_checkin', checkin)
    if report is not None:
        monkeypatch.setattr(runtime.checkin.client, 'report_activity', report)
    if growth is not None:
        monkeypatch.setattr(runtime.checkin.client, 'growth_state', growth)

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'cached': False, 'error': None}

    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)


async def ok_checkin(variant, secrets):
    return CheckinResult('ok', '签到成功')


async def ok_report(variant, secrets):
    return ActivityResult('ok', '活跃上报成功')


async def no_growth(variant, secrets):
    return GrowthState(True, days=1, tiers=(), claimed={}, message='连登 1 天')


async def test_checkin_single_returns_202_and_finishes(client, runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)
    stub_actions(monkeypatch, runtime, checkin=ok_checkin, report=ok_report, growth=no_growth)
    response = await client.post(f"/api/accounts/{account['id']}/checkin")
    assert response.status_code == 202
    job_id = response.json()['jobId']
    job = await wait_job(client, job_id)
    assert job['status'] == 'done'
    assert job['type'] == 'checkin.run'
    assert job['result']['ok'] == 1
    entry = job['result']['accounts'][0]
    assert entry['checkin']['status'] == 'ok'

    logs = (await client.get(f"/api/checkin/logs?accountId={account['id']}")).json()['logs']
    assert any(item['kind'] == 'checkin' and item['status'] == 'ok' for item in logs)


async def test_checkin_dedupe_returns_200(client, runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)
    gate = asyncio.Event()

    async def slow(variant, secrets):
        await gate.wait()
        return CheckinResult('ok', 'ok')

    stub_actions(monkeypatch, runtime, checkin=slow, report=ok_report, growth=no_growth)
    first = await client.post(f"/api/accounts/{account['id']}/checkin")
    second = await client.post(f"/api/accounts/{account['id']}/checkin")
    assert first.status_code == 202
    assert second.status_code == 200
    assert first.json()['jobId'] == second.json()['jobId']
    gate.set()
    await wait_job(client, first.json()['jobId'])


async def test_checkin_unknown_account_404(client) -> None:
    response = await client.post('/api/accounts/acc_missing/checkin')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'account_not_found'


async def test_checkin_all_counts_accounts(client, runtime, seed_account, monkeypatch) -> None:
    seed_account(uid='u-11111111', token_expires_at=FAR_FUTURE)
    seed_account(uid='u-22222222', token_expires_at=FAR_FUTURE)
    stub_actions(monkeypatch, runtime, checkin=ok_checkin, report=ok_report, growth=no_growth)
    response = await client.post('/api/accounts/checkin')
    assert response.status_code == 202
    job = await wait_job(client, response.json()['jobId'])
    assert job['total'] == 2
    assert job['result']['total'] == 2


async def test_checkin_all_without_accounts_still_completes(client, runtime, monkeypatch) -> None:
    stub_actions(monkeypatch, runtime, checkin=ok_checkin, report=ok_report, growth=no_growth)
    response = await client.post('/api/accounts/checkin')
    assert response.status_code == 202
    job = await wait_job(client, response.json()['jobId'])
    assert job['status'] == 'done'
    assert job['result']['total'] == 0


async def test_checkin_logs_filter_and_limit(client, runtime, seed_account) -> None:
    first = seed_account(uid='u-11111111')
    second = seed_account(uid='u-22222222')
    for index in range(3):
        runtime.store.add_checkin_log(first['id'], 'checkin', 'ok', f'log-{index}')
    runtime.store.add_checkin_log(second['id'], 'active', 'ok', 'other')

    logs = (await client.get(f"/api/checkin/logs?accountId={first['id']}&limit=2")).json()['logs']
    assert len(logs) == 2
    assert all(item['accountId'] == first['id'] for item in logs)
    assert logs[0]['message'] == 'log-2'  # 最新在前

    all_logs = (await client.get('/api/checkin/logs')).json()['logs']
    assert {item['accountId'] for item in all_logs} == {first['id'], second['id']}


async def test_checkin_logs_reject_bad_limit(client) -> None:
    response = await client.get('/api/checkin/logs?limit=0')
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


async def test_settings_get_defaults(client) -> None:
    body = (await client.get('/api/settings')).json()
    assert body['scheduler']['checkin'] == {'enabled': True, 'times': ['09:00']}
    assert body['scheduler']['keepalive'] == {'enabled': True, 'times': ['22:00']}
    assert body['scheduler']['active'] == {'enabled': False, 'times': ['10:00']}
    assert body['credits'] == {'cacheTtlSec': 60, 'staleSec': 300, 'autoRefreshMinutes': 0}


async def test_settings_put_partial_and_hot_effect(client, runtime) -> None:
    response = await client.put(
        '/api/settings',
        json={
            'scheduler': {'active': {'enabled': True, 'times': ['11:00']}},
            'credits': {'cacheTtlSec': 0, 'staleSec': 60},
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body['scheduler']['active'] == {'enabled': True, 'times': ['11:00']}
    assert body['scheduler']['checkin'] == {'enabled': True, 'times': ['09:00']}  # 未提的保持
    # 热生效：调度计划 / 积分 TTL / stale 阈值即时切换
    assert runtime.scheduler.plan().active.enabled is True
    assert runtime.credits.ttl_sec() == 0
    assert runtime.store.stale_sec() == 60
    persisted = (await client.get('/api/settings')).json()
    assert persisted['credits']['cacheTtlSec'] == 0


@pytest.mark.parametrize(
    'payload',
    [
        {'unknown': {}},
        {'scheduler': {'nope': {'enabled': True}}},
        {'scheduler': {'checkin': {'times': ['25:00']}}},
        {'scheduler': {'checkin': {'times': []}}},
        {'scheduler': {'checkin': {'enabled': 'yes'}}},
        {'scheduler': {'checkin': {'extra': 1}}},
        {'credits': {'cacheTtlSec': 'x'}},
        {'credits': {'staleSec': 5}},
        {'credits': {'nope': 1}},
        {'credits': {'autoRefreshMinutes': -1}},
        {'credits': {'autoRefreshMinutes': 1441}},
        {'credits': {'autoRefreshMinutes': 1.5}},
        {'credits': {'autoRefreshMinutes': True}},
        {'credits': {'autoRefreshMinutes': '30'}},
    ],
)
async def test_settings_invalid_values_422(client, payload) -> None:
    response = await client.put('/api/settings', json=payload)
    assert response.status_code == 422
    body = response.json()
    assert body['error']['code'] == 'invalid_request'
    assert body['error']['details'].get('field')


async def test_settings_invalid_does_not_persist(client) -> None:
    before = (await client.get('/api/settings')).json()
    assert (await client.put('/api/settings', json={'credits': {'staleSec': 1}})).status_code == 422
    assert (await client.get('/api/settings')).json() == before


async def test_settings_normalizes_times(client) -> None:
    response = await client.put('/api/settings', json={'scheduler': {'checkin': {'times': ['9:5', '21:00']}}})
    assert response.status_code == 200
    assert response.json()['scheduler']['checkin']['times'] == ['09:05', '21:00']


@pytest.mark.parametrize('minutes', [0, 30, 1440])
async def test_settings_auto_refresh_minutes_accepts_bounds(client, runtime, minutes) -> None:
    response = await client.put('/api/settings', json={'credits': {'autoRefreshMinutes': minutes}})
    assert response.status_code == 200
    assert response.json()['credits']['autoRefreshMinutes'] == minutes
    assert (await client.get('/api/settings')).json()['credits']['autoRefreshMinutes'] == minutes
    assert runtime.settings_store.credits_auto_refresh_minutes() == minutes


async def test_settings_auto_refresh_defaults_off(client, runtime) -> None:
    body = (await client.get('/api/settings')).json()
    assert body['credits']['autoRefreshMinutes'] == 0
    state = runtime.scheduler.credits_state()
    assert state['enabled'] is False
    assert state['nextRunAt'] is None


async def test_settings_auto_refresh_hot_update_resets_scheduler(client, runtime) -> None:
    response = await client.put('/api/settings', json={'credits': {'autoRefreshMinutes': 15}})
    assert response.status_code == 200
    state = runtime.scheduler.credits_state()
    assert state['enabled'] is True
    assert state['intervalMinutes'] == 15
    assert state['nextRunAt'] is not None


async def test_settings_auto_rotate_switch_when_running(client, runtime) -> None:
    response = await client.put('/api/settings', json={'autoRotate': {'switchWhenRunning': True}})
    assert response.status_code == 200
    assert response.json()['autoRotate']['switchWhenRunning'] is True
    assert runtime.settings_store.auto_rotate().switch_when_running is True
    assert (await client.get('/api/settings')).json()['autoRotate']['switchWhenRunning'] is True


async def test_settings_auto_rotate_switch_when_running_rejects_non_bool(client) -> None:
    response = await client.put('/api/settings', json={'autoRotate': {'switchWhenRunning': 'true'}})
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'
