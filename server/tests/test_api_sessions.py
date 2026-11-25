"""会话代理 API（按 sidecar 6553f61 的真实契约：枚举 / 详情 / 复制任务）。"""
from __future__ import annotations

import json

import httpx
import pytest
import respx

from tests.test_api_switch import SIDECAR, sidecar_up, wait_job


def clear_uid(runtime, account_id: str, token: str = 'tok-no-uid-123456') -> None:
    """把凭据里的 uid 抹掉（模拟旧账号/上游没返回 uid）。"""
    runtime.store.apply_refresh(
        account_id,
        secrets={'access_token': token, 'uid': '', 'raw': {}},
        token_expires_at=None,
    )


async def test_sessions_list_forwards_account_context_without_token(client, seed_account) -> None:
    account = seed_account(uid='u-12345678', access_token='tok-session-secret-123456')
    payload = {
        'sessions': [
            {
                'id': '0b6f0b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b',
                'title': 'hello',
                'updatedAt': 1_763_000_000_000,
                'messageCount': 12,
                'bytes': 3456,
                'workspace': 'proj-a',
            }
        ],
        'source': {
            'client': 'workbuddy',
            'accountId': account['id'],
            'uid': 'u-12345678',
            'variant': 'cn',
            'roots': ['D:/tmp/wb'],
        },
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/sessions').mock(return_value=httpx.Response(200, json=payload))
        response = await client.get(
            f"/api/sessions?client=workbuddy&accountId={account['id']}&roots=D:/tmp/wb"
        )
    assert response.status_code == 200
    assert response.json() == payload
    query = dict(route.calls.last.request.url.params)
    assert query == {
        'client': 'workbuddy',
        'accountId': account['id'],
        'variant': 'cn',
        'uid': 'u-12345678',
        'roots': 'D:/tmp/wb',
    }
    assert 'tok-session-secret-123456' not in str(route.calls.last.request.url)


async def test_sessions_list_requires_client_and_account(client) -> None:
    response = await client.get('/api/sessions')
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


async def test_sessions_list_rejects_unknown_client(client, seed_account) -> None:
    account = seed_account()
    response = await client.get(f"/api/sessions?client=sublime&accountId={account['id']}")
    assert response.status_code == 422


@pytest.mark.parametrize('client_name', ['ide', 'vscode'])
async def test_sessions_uid_required_clients(client, runtime, seed_account, client_name: str) -> None:
    account = seed_account()
    clear_uid(runtime, account['id'])
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/sessions').mock(return_value=httpx.Response(200, json={'sessions': []}))
        response = await client.get(f"/api/sessions?client={client_name}&accountId={account['id']}")
    assert response.status_code == 422
    assert 'uid' in response.json()['error']['message']
    assert route.call_count == 0


async def test_sessions_vscode_forwards_uid_and_variant(client, seed_account) -> None:
    account = seed_account(uid='u-12345678')
    payload = {'sessions': [], 'source': {'client': 'vscode', 'accountId': account['id']}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/sessions').mock(return_value=httpx.Response(200, json=payload))
        response = await client.get(f"/api/sessions?client=vscode&accountId={account['id']}")
    assert response.status_code == 200
    query = dict(route.calls.last.request.url.params)
    assert query == {
        'client': 'vscode',
        'accountId': account['id'],
        'variant': 'cn',
        'uid': 'u-12345678',
    }


async def test_sessions_workbuddy_tolerates_missing_uid(client, runtime, seed_account) -> None:
    account = seed_account()
    clear_uid(runtime, account['id'])
    payload = {'sessions': [], 'source': {'client': 'workbuddy', 'uid': None}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/sessions').mock(return_value=httpx.Response(200, json=payload))
        response = await client.get(f"/api/sessions?client=workbuddy&accountId={account['id']}")
    assert response.status_code == 200
    query = dict(route.calls.last.request.url.params)
    assert 'uid' not in query  # 由 sidecar 从登录态文件推断


async def test_session_detail_proxy(client, seed_account) -> None:
    account = seed_account(uid='u-12345678')
    session_id = '0b6f0b7e1c2d4e5f8a9b0c1d2e3f4a5b'
    payload = {
        'id': session_id,
        'title': 'hello',
        'updatedAt': 1_763_000_000_000,
        'messageCount': 3,
        'bytes': 100,
        'workspace': 'proj-a',
        'firstUserMessage': 'hi there',
        'source': {'client': 'ide', 'accountId': account['id'], 'uid': 'u-12345678'},
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/sessions/ide/{session_id}').mock(
            return_value=httpx.Response(200, json=payload)
        )
        response = await client.get(f"/api/sessions/ide/{session_id}?accountId={account['id']}")
    assert response.status_code == 200
    assert response.json() == payload
    params = dict(route.calls.last.request.url.params)
    assert params == {
        'accountId': account['id'],
        'variant': 'cn',
        'uid': 'u-12345678',
    }
    assert 'client' not in params  # client 只在路径里，查询串不重复


async def test_session_detail_not_found(client, seed_account) -> None:
    account = seed_account()
    error = {'error': {'code': 'session_not_found', 'message': '会话不存在', 'details': {}}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/sessions/workbuddy/s404').mock(return_value=httpx.Response(404, json=error))
        response = await client.get(f"/api/sessions/workbuddy/s404?accountId={account['id']}")
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'session_not_found'


async def test_sessions_copy_returns_202_and_job_result(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    sidecar_job = {
        'id': 'sjob_copy',
        'type': 'session.copy',
        'status': 'done',
        'progress': 100,
        'total': 100,
        'message': '完成',
        'result': {
            'ok': True,
            'client': 'workbuddy',
            'fromAccountId': source['id'],
            'toAccountId': target['id'],
            'copiedCount': 1,
            'errorCount': 0,
            'copies': [
                {
                    'sourceId': 's1',
                    'newId': 's1-copy',
                    'status': 'copied',
                    'workspace': 'proj-a',
                    'hadExistingTarget': False,
                }
            ],
            'linkSuggestion': {
                'client': 'workbuddy',
                'sourceAccountId': source['id'],
                'copies': [{'accountId': target['id'], 'sessionId': 's1-copy'}],
            },
        },
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        copy_route = mock.post(f'{SIDECAR}/sessions/copy').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_copy'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_copy').mock(
            side_effect=[
                httpx.Response(200, json={**sidecar_job, 'status': 'running', 'progress': 40}),
                httpx.Response(200, json=sidecar_job),
            ]
        )
        response = await client.post(
            '/api/sessions/copy',
            json={
                'fromAccountId': source['id'],
                'toAccountId': target['id'],
                'client': 'workbuddy',
                'sessionIds': ['s1'],
                'options': {'restart': False},
            },
        )
        assert response.status_code == 202
        job = await wait_job(client, response.json()['jobId'])

    assert job['status'] == 'done'
    assert job['type'] == 'session.copy'
    result = job['result']
    assert result['linkSuggestion']['copies'][0]['sessionId'] == 's1-copy'
    assert result['sidecar']['result']['copiedCount'] == 1
    assert result['sessionIds'] == ['s1']

    sent = json.loads(copy_route.calls.last.request.content)
    assert sent['fromAccountId'] == source['id']
    assert sent['toAccountId'] == target['id']
    assert sent['fromAccount'] == {'accountId': source['id'], 'uid': 'u-11111111', 'variant': 'cn'}
    assert sent['toAccount'] == {'accountId': target['id'], 'uid': 'u-22222222', 'variant': 'cn'}
    assert sent['options'] == {'restart': False}
    assert 'accessToken' not in json.dumps(sent)


async def test_sessions_copy_rejects_empty_session_ids(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    response = await client.post(
        '/api/sessions/copy',
        json={'fromAccountId': source['id'], 'toAccountId': target['id'], 'client': 'workbuddy'},
    )
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


async def test_sessions_copy_rejects_same_account(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(f'{SIDECAR}/sessions/copy').mock(
            return_value=httpx.Response(202, json={'jobId': 'x'})
        )
        response = await client.post(
            '/api/sessions/copy',
            json={
                'fromAccountId': source['id'],
                'toAccountId': source['id'],
                'client': 'workbuddy',
                'sessionIds': ['s1'],
            },
        )
    assert response.status_code == 422
    assert route.call_count == 0


async def test_sessions_copy_requires_uid(client, runtime, seed_account) -> None:
    source = seed_account()
    clear_uid(runtime, source['id'])
    target = seed_account(uid='u-22222222')
    response = await client.post(
        '/api/sessions/copy',
        json={
            'fromAccountId': source['id'],
            'toAccountId': target['id'],
            'client': 'workbuddy',
            'sessionIds': ['s1'],
        },
    )
    assert response.status_code == 422
    assert 'uid' in response.json()['error']['message']


async def test_sessions_copy_sidecar_conflict_maps_to_409(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    error = {
        'error': {
            'code': 'session_copy_in_progress',
            'message': '已有客户端变更任务（切号或会话复制）在执行',
            'details': {'jobId': 'job_busy'},
        }
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/sessions/copy').mock(return_value=httpx.Response(409, json=error))
        response = await client.post(
            '/api/sessions/copy',
            json={
                'fromAccountId': source['id'],
                'toAccountId': target['id'],
                'client': 'workbuddy',
                'sessionIds': ['s1'],
            },
        )
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'session_copy_in_progress'


async def test_sessions_copy_local_dedupe(client, runtime, seed_account, monkeypatch) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    monkeypatch.setattr(runtime.jobs, 'active_for', lambda key: 'job_running')
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(f'{SIDECAR}/sessions/copy').mock(
            return_value=httpx.Response(202, json={'jobId': 'x'})
        )
        response = await client.post(
            '/api/sessions/copy',
            json={
                'fromAccountId': source['id'],
                'toAccountId': target['id'],
                'client': 'workbuddy',
                'sessionIds': ['s1'],
            },
        )
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'session_copy_in_progress'
    assert route.call_count == 0


async def test_sessions_copy_unknown_account_404(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    response = await client.post(
        '/api/sessions/copy',
        json={
            'fromAccountId': source['id'],
            'toAccountId': 'acc_missing',
            'client': 'workbuddy',
            'sessionIds': ['s1'],
        },
    )
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'account_not_found'


async def test_sessions_copy_roots_passthrough(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(f'{SIDECAR}/sessions/copy').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_roots'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_roots').mock(
            return_value=httpx.Response(
                200,
                json={'id': 'sjob_roots', 'status': 'done', 'progress': 100, 'total': 100, 'result': {}},
            )
        )
        response = await client.post(
            '/api/sessions/copy',
            json={
                'fromAccountId': source['id'],
                'toAccountId': target['id'],
                'client': 'workbuddy',
                'sessionIds': ['s1'],
                'roots': ['D:/tmp/src', 'D:/tmp/dst'],
            },
        )
        assert response.status_code == 202
        await wait_job(client, response.json()['jobId'])
    sent = json.loads(route.calls.last.request.content)
    assert sent['roots'] == ['D:/tmp/src', 'D:/tmp/dst']
