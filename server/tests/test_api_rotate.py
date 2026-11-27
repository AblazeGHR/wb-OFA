"""自动轮换 API 与 autoRotate 设置：run-now job、状态、校验。"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from ofa.ids import iso_after, parse_iso
from tests.test_api_switch import SIDECAR, sidecar_up, wait_job

SWITCH_JOB = {
    'id': 'sjob_rotate',
    'type': 'switch.run',
    'status': 'done',
    'progress': 100,
    'total': 100,
    'message': 'CLI settings 已更新',
    'result': {'ok': True, 'target': 'cli', 'uidMasked': 'u***5678', 'restartRequired': False},
    'error': None,
}


def clients_payload(*, running: bool = False) -> dict:
    return {
        'clients': [
            {
                'target': 'cli',
                'installed': True,
                'running': running,
                'runningKnown': True,
                'supported': True,
                'version': None,
                'accountId': None,
                'detail': {},
            }
        ],
        'probedAt': '2026-11-26T00:00:00+08:00',
    }


def fake_credits(monkeypatch, runtime) -> None:
    async def refresh(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'accountId': account_id, 'remaining': None, 'cached': False, 'error': None}

    monkeypatch.setattr(runtime.credits, 'refresh', refresh)


def seed_rotatable(runtime, seed_account) -> dict:
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(
        account['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400)
    )
    return account


async def test_run_now_creates_job_and_writes_log(client, runtime, seed_account, monkeypatch) -> None:
    account = seed_rotatable(runtime, seed_account)
    fake_credits(monkeypatch, runtime)
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=SWITCH_JOB))
        response = await client.post('/api/rotate/run-now')
        assert response.status_code == 202
        job = await wait_job(client, response.json()['jobId'])

    assert job['type'] == 'rotate.run'
    assert job['status'] == 'done'
    assert job['result']['status'] == 'done'
    assert job['result']['account']['id'] == account['id']
    logs = runtime.store.list_checkin_logs(account['id'])
    assert (logs[0]['kind'], logs[0]['status']) == ('rotate', 'ok')


async def test_run_now_dedupes_running_job(client, runtime, seed_account, monkeypatch) -> None:
    seed_rotatable(runtime, seed_account)
    gate = asyncio.Event()

    async def slow(*, handle=None, source='manual'):
        await gate.wait()
        return {'status': 'done', 'reason': 'switched'}

    monkeypatch.setattr(runtime.rotate, 'run', slow)
    first = await client.post('/api/rotate/run-now')
    second = await client.post('/api/rotate/run-now')
    assert first.status_code == 202
    assert second.status_code == 200
    assert first.json()['jobId'] == second.json()['jobId']
    gate.set()
    await wait_job(client, first.json()['jobId'])


async def test_status_defaults(client) -> None:
    body = (await client.get('/api/rotate/status')).json()
    assert body == {
        'enabled': False,
        'strategy': 'soonest',
        'lastRunAt': None,
        'lastResult': None,
        'nextRunAt': None,
    }


async def test_status_after_run_and_enable(client, runtime, seed_account, monkeypatch) -> None:
    seed_rotatable(runtime, seed_account)
    fake_credits(monkeypatch, runtime)
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=SWITCH_JOB))
        accepted = await client.post('/api/rotate/run-now')
        await wait_job(client, accepted.json()['jobId'])

    body = (await client.get('/api/rotate/status')).json()
    assert body['enabled'] is False
    assert body['lastRunAt'] is not None
    assert body['lastResult']['status'] == 'done'
    assert body['nextRunAt'] is None  # 未启用 → 不排程

    await client.put('/api/settings', json={'autoRotate': {'enabled': True, 'intervalMinutes': 10}})
    enabled = (await client.get('/api/rotate/status')).json()
    assert enabled['enabled'] is True
    next_run = parse_iso(enabled['nextRunAt'])
    assert next_run is not None
    remaining = (next_run.timestamp() - parse_iso(iso_after(0)).timestamp())
    assert 9 * 60 <= remaining <= 11 * 60


async def test_settings_auto_rotate_defaults(client) -> None:
    body = (await client.get('/api/settings')).json()
    assert body['autoRotate'] == {
        'enabled': False,
        'strategy': 'soonest',
        'intervalMinutes': 30,
        'target': 'cli',
        'switchWhenRunning': False,
    }


async def test_settings_auto_rotate_partial_update(client) -> None:
    response = await client.put(
        '/api/settings', json={'autoRotate': {'enabled': True, 'strategy': 'richest'}}
    )
    assert response.status_code == 200
    section = response.json()['autoRotate']
    assert section['enabled'] is True
    assert section['strategy'] == 'richest'
    assert section['intervalMinutes'] == 30  # 未提字段保持
    assert (await client.get('/api/settings')).json()['autoRotate'] == section


@pytest.mark.parametrize(
    'payload',
    [
        {'autoRotate': {'strategy': 'cheapest'}},
        {'autoRotate': {'strategy': 1}},
        {'autoRotate': {'intervalMinutes': 4}},
        {'autoRotate': {'intervalMinutes': 1441}},
        {'autoRotate': {'intervalMinutes': '30'}},
        {'autoRotate': {'enabled': 'yes'}},
        {'autoRotate': {'target': 'ide'}},
        {'autoRotate': {'target': 'vscode'}},
        {'autoRotate': {'unknown': 1}},
    ],
)
async def test_settings_auto_rotate_invalid_422(client, payload) -> None:
    response = await client.put('/api/settings', json=payload)
    assert response.status_code == 422
    body = response.json()
    assert body['error']['code'] == 'invalid_request'
    assert body['error']['details'].get('field')


async def test_settings_auto_rotate_invalid_not_persisted(client) -> None:
    before = (await client.get('/api/settings')).json()
    assert (await client.put('/api/settings', json={'autoRotate': {'intervalMinutes': 2}})).status_code == 422
    assert (await client.get('/api/settings')).json() == before


async def test_settings_auto_rotate_can_be_disabled_again(client) -> None:
    await client.put('/api/settings', json={'autoRotate': {'enabled': True}})
    response = await client.put('/api/settings', json={'autoRotate': {'enabled': False}})
    assert response.status_code == 200
    assert response.json()['autoRotate']['enabled'] is False
