"""切号 / 客户端探测 / 会话代理 API（sidecar 全部用 respx mock）。"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import time

import httpx
import respx

from tests.conftest import async_client

SIDECAR = 'http://127.0.0.1:7871'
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


def sidecar_up(mock) -> None:
    mock.get(f'{SIDECAR}/health').mock(
        return_value=httpx.Response(200, json={'ok': True, 'coreVersion': '0.1.57'})
    )


def sidecar_down(mock) -> None:
    mock.get(f'{SIDECAR}/health').mock(side_effect=httpx.ConnectError('refused'))


CLIENTS_BODY = {
    'clients': [
        {
            'target': 'workbuddy',
            'installed': True,
            'running': False,
            'runningKnown': True,
            'accountId': None,
            'version': '5.5.3',
            'supported': True,
            'detail': {},
        }
    ],
    'probedAt': '2026-11-26T00:00:00+08:00',
}


async def test_clients_passthrough_with_sidecar_status(client, runtime, monkeypatch) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=CLIENTS_BODY))
        response = await client.get('/api/clients')
    assert response.status_code == 200
    body = response.json()
    assert body['clients'] == CLIENTS_BODY['clients']
    assert body['probedAt'] == CLIENTS_BODY['probedAt']
    assert body['sidecar'] == 'ready'


async def test_clients_sidecar_down_returns_503(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_down(mock)
        mock.get(f'{SIDECAR}/clients').mock(side_effect=httpx.ConnectError('refused'))
        response = await client.get('/api/clients')
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'sidecar_unavailable'


async def test_health_reports_sidecar_state(client, runtime, monkeypatch) -> None:
    assert (await client.get('/api/health')).json()['sidecar'] == 'down'
    monkeypatch.setattr(runtime.sidecar_supervisor, '_state', 'ready')
    assert (await client.get('/api/health')).json()['sidecar'] == 'ready'


async def test_switch_creates_job_and_writes_back_progress(client, runtime, seed_account) -> None:
    account = seed_account()
    sidecar_job = {
        'id': 'sjob_1',
        'type': 'switch.run',
        'status': 'done',
        'progress': 100,
        'total': 100,
        'message': 'WorkBuddy 登录态已更新',
        'result': {'ok': True, 'target': 'workbuddy', 'uidMasked': 'u***5678'},
        'error': None,
        'target': 'workbuddy',
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        switch_route = mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_1'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_1').mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={**sidecar_job, 'status': 'running', 'progress': 40, 'message': '写入中'},
                ),
                httpx.Response(200, json=sidecar_job),
            ]
        )
        response = await client.post(
            '/api/switch',
            json={'target': 'workbuddy', 'accountId': account['id'], 'options': {'restart': False}},
        )
        assert response.status_code == 202
        job = await wait_job(client, response.json()['jobId'])

    assert job['status'] == 'done'
    assert job['type'] == 'switch.run'
    assert job['progress'] == 100
    result = job['result']
    assert result['sidecarJobId'] == 'sjob_1'
    assert result['sidecar']['result']['ok'] is True

    sent = json.loads(switch_route.calls.last.request.content)
    assert sent['target'] == 'workbuddy'
    assert sent['account']['id'] == account['id']
    assert sent['account']['variant'] == 'cn'
    assert sent['account']['accessToken']
    assert sent['account']['raw']['account']['uid'].startswith('u-')
    assert sent['options']['restart'] is False


async def test_switch_conflict_when_local_job_active(client, runtime, seed_account, monkeypatch) -> None:
    account = seed_account()
    monkeypatch.setattr(runtime.jobs, 'active_for', lambda key: 'job_running')
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'x'}))
        response = await client.post('/api/switch', json={'target': 'all', 'accountId': account['id']})
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'switch_in_progress'
    assert route.call_count == 0


async def test_switch_sidecar_conflict_maps_to_409(client, seed_account) -> None:
    account = seed_account()
    error = {'error': {'code': 'switch_in_progress', 'message': '已有切换任务', 'details': {'jobId': 'j'}}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(409, json=error))
        response = await client.post('/api/switch', json={'target': 'all', 'accountId': account['id']})
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'switch_in_progress'


async def test_switch_unknown_account_404(client) -> None:
    response = await client.post('/api/switch', json={'target': 'all', 'accountId': 'acc_missing'})
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'account_not_found'


async def test_switch_without_token_422(client, seed_account) -> None:
    account = seed_account(access_token='')
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'x'}))
        response = await client.post('/api/switch', json={'target': 'all', 'accountId': account['id']})
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'
    assert route.call_count == 0


async def test_switch_sidecar_unavailable_503(client, seed_account) -> None:
    account = seed_account()
    with respx.mock(assert_all_called=False) as mock:
        sidecar_down(mock)
        mock.post(f'{SIDECAR}/switch').mock(side_effect=httpx.ConnectError('refused'))
        response = await client.post('/api/switch', json={'target': 'all', 'accountId': account['id']})
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'sidecar_unavailable'


async def test_switch_job_error_is_reported(client, seed_account) -> None:
    account = seed_account()
    error_job = {
        'id': 'sjob_err',
        'status': 'error',
        'progress': 50,
        'total': 100,
        'message': '关闭客户端失败',
        'error': {'code': 'client_running', 'message': '客户端仍在运行', 'details': {'stage': 'close'}},
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'sjob_err'}))
        mock.get(f'{SIDECAR}/jobs/sjob_err').mock(return_value=httpx.Response(200, json=error_job))
        response = await client.post('/api/switch', json={'target': 'workbuddy', 'accountId': account['id']})
        job = await wait_job(client, response.json()['jobId'])
    assert job['status'] == 'error'
    assert job['error']['code'] == 'client_running'
    assert job['error']['details'] == {'stage': 'close'}


async def test_switch_times_out(settings, make_app) -> None:
    fast = dataclasses.replace(settings, switch_timeout_sec=0.05, switch_poll_sec=0.01)
    app, runtime = make_app(fast)
    account = runtime.store.upsert_login(
        variant='cn',
        uid='u-12345678',
        nickname='Ablaze',
        enterprise_id='',
        token_expires_at=None,
        secrets={'access_token': 'tok-timeout-123456', 'uid': 'u-12345678'},
    )
    running = {
        'id': 'sjob_slow',
        'status': 'running',
        'progress': 10,
        'total': 100,
        'message': '慢慢来',
    }
    async with async_client(app) as client:
        with respx.mock(assert_all_called=False) as mock:
            sidecar_up(mock)
            mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'sjob_slow'}))
            mock.get(f'{SIDECAR}/jobs/sjob_slow').mock(return_value=httpx.Response(200, json=running))
            response = await client.post(
                '/api/switch', json={'target': 'all', 'accountId': account['id']}
            )
            assert response.status_code == 202
            job = await wait_job(client, response.json()['jobId'])
    assert job['status'] == 'error'
    assert job['error']['code'] == 'switch_timeout'


async def test_switch_does_not_leak_token(client, runtime, seed_account, caplog) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    account = seed_account(access_token='tok-switch-secret-123456')
    sidecar_job = {'id': 'sjob_1', 'status': 'done', 'progress': 100, 'total': 100, 'result': {'ok': True}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'sjob_1'}))
        mock.get(f'{SIDECAR}/jobs/sjob_1').mock(return_value=httpx.Response(200, json=sidecar_job))
        response = await client.post('/api/switch', json={'target': 'all', 'accountId': account['id']})
        job = await wait_job(client, response.json()['jobId'])

    blob = json.dumps(job, ensure_ascii=False) + response.text + caplog.text
    assert 'tok-switch-secret-123456' not in blob
    assert json.dumps(job).count('accessToken') == 0


async def test_sidecar_crash_keeps_main_service_alive(client, runtime) -> None:
    runtime.sidecar_supervisor._state = 'ready'
    with respx.mock(assert_all_called=False) as mock:
        sidecar_down(mock)
        mock.get(f'{SIDECAR}/clients').mock(side_effect=httpx.ConnectError('refused'))
        response = await client.get('/api/clients')
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'sidecar_unavailable'
    # 状态立即反映为 down；主服务其它接口照常
    assert runtime.sidecar_status() == 'down'
    assert (await client.get('/api/health')).json()['sidecar'] == 'down'
    assert (await client.get('/api/accounts')).status_code == 200


def _uid_hash(variant: str, uid: str) -> str:
    import hashlib

    return hashlib.sha256(f'{variant}:{uid}'.encode('utf-8')).hexdigest()


async def test_clients_maps_sidecar_uid_hash_to_account_ids(
    client, seed_account
) -> None:
    cn = seed_account(uid='u-11111111', variant='cn', nickname='国内号')
    ai = seed_account(uid='u-22222222', variant='ai', nickname='国际号')
    body = {
        'clients': [
            {
                'target': 'workbuddy',
                'installed': True,
                'accounts': [
                    {'variant': 'cn', 'uidHash': _uid_hash('cn', 'u-11111111')},
                    {'variant': 'cn', 'uidHash': _uid_hash('cn', 'u-99999999')},  # 未收录
                ],
            },
            {
                'target': 'ide',
                'installed': True,
                'accounts': [{'variant': 'ai', 'uidHash': _uid_hash('ai', 'u-22222222')}],
            },
        ],
        'probedAt': '2026-11-26T00:00:00+08:00',
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=body))
        response = await client.get('/api/clients')

    assert response.status_code == 200
    clients = {item['target']: item for item in response.json()['clients']}
    assert clients['workbuddy']['accountIds'] == [cn['id']]
    assert clients['workbuddy']['accountId'] == cn['id']
    assert clients['ide']['accountIds'] == [ai['id']]
    assert clients['ide']['accountId'] == ai['id']
    assert 'accounts' not in clients['workbuddy']
    assert 'uidHash' not in response.text


async def test_clients_maps_multiple_accounts_and_dedupes(client, seed_account) -> None:
    first = seed_account(uid='u-11111111', variant='cn')
    second = seed_account(uid='u-22222222', variant='cn')
    hashed_first = _uid_hash('cn', 'u-11111111')
    body = {
        'clients': [
            {
                'target': 'workbuddy',
                'installed': True,
                'running': True,
                'accounts': [
                    {'variant': 'cn', 'uidHash': hashed_first},
                    {'variant': 'cn', 'uidHash': _uid_hash('cn', 'u-22222222')},
                    {'variant': 'cn', 'uidHash': hashed_first.upper()},  # 大写也应命中且去重
                ],
            }
        ],
        'probedAt': None,
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=body))
        response = await client.get('/api/clients')

    item = response.json()['clients'][0]
    assert item['accountIds'] == [first['id'], second['id']]
    assert item['accountId'] == first['id']


async def test_clients_no_match_keeps_account_id_null(client) -> None:
    body = {
        'clients': [
            {
                'target': 'workbuddy',
                'installed': False,
                'accounts': [{'variant': 'cn', 'uidHash': _uid_hash('cn', 'u-40440440')}],
            }
        ]
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=body))
        response = await client.get('/api/clients')

    item = response.json()['clients'][0]
    assert item['accountIds'] == []
    assert item['accountId'] is None
    assert 'uidHash' not in response.text


async def test_clients_without_accounts_field_unchanged(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=CLIENTS_BODY))
        response = await client.get('/api/clients')

    assert response.status_code == 200
    item = response.json()['clients'][0]
    assert item['accountId'] is None
    assert 'accountIds' not in item
    assert item == CLIENTS_BODY['clients'][0]
