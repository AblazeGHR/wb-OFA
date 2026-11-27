"""客户端退出登录代理：透传、409/400/500 映射、audit 与 sidecar 不可用。"""
from __future__ import annotations

import json

import httpx
import respx

from tests.test_api_switch import SIDECAR, sidecar_down, sidecar_up

LOGOUT_BODY = {
    'ok': True,
    'target': 'workbuddy',
    'variant': 'cn',
    'cleared': ['settings.json', 'auth.json'],
    'message': '已退出登录',
}


async def test_logout_success_passthrough(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(f'{SIDECAR}/logout').mock(
            return_value=httpx.Response(200, json=LOGOUT_BODY)
        )
        response = await client.post(
            '/api/clients/logout', json={'target': 'workbuddy', 'variant': 'cn'}
        )

    assert response.status_code == 200
    assert response.json() == LOGOUT_BODY
    sent = route.calls.last.request
    assert json.loads(sent.content) == {'target': 'workbuddy', 'variant': 'cn'}
    assert 'token' not in response.text.lower()


async def test_logout_without_variant_omits_field(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(f'{SIDECAR}/logout').mock(
            return_value=httpx.Response(200, json={**LOGOUT_BODY, 'target': 'cli', 'variant': None})
        )
        response = await client.post('/api/clients/logout', json={'target': 'cli'})

    assert response.status_code == 200
    assert json.loads(route.calls.last.request.content) == {'target': 'cli'}


async def test_logout_client_running_maps_to_409(client) -> None:
    error = {
        'error': {
            'code': 'client_running',
            'message': 'WorkBuddy 正在运行，请先退出应用',
            'details': {'target': 'workbuddy'},
        }
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/logout').mock(return_value=httpx.Response(409, json=error))
        response = await client.post('/api/clients/logout', json={'target': 'workbuddy'})

    assert response.status_code == 409
    body = response.json()
    assert body['error']['code'] == 'client_running'
    assert '正在运行' in body['error']['message']


async def test_logout_sidecar_400_maps_to_422(client) -> None:
    error = {'error': {'code': 'invalid_request', 'message': '不支持的 target'}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/logout').mock(return_value=httpx.Response(400, json=error))
        response = await client.post('/api/clients/logout', json={'target': 'jetbrains'})

    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


async def test_logout_sidecar_500_maps_to_502(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/logout').mock(
            return_value=httpx.Response(500, json={'error': {'code': 'io_error', 'message': '写失败'}})
        )
        response = await client.post('/api/clients/logout', json={'target': 'ide'})

    assert response.status_code == 502
    assert response.json()['error']['code'] == 'io_error'


async def test_logout_sidecar_unavailable_returns_502(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_down(mock)
        mock.post(f'{SIDECAR}/logout').mock(side_effect=httpx.ConnectError('refused'))
        response = await client.post('/api/clients/logout', json={'target': 'vscode'})

    assert response.status_code == 502
    assert response.json()['error']['code'] == 'sidecar_unavailable'


async def test_logout_writes_audit_without_secrets(client, runtime) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/logout').mock(
            return_value=httpx.Response(200, json=LOGOUT_BODY)
        )
        response = await client.post(
            '/api/clients/logout', json={'target': 'workbuddy', 'variant': 'ai'}
        )
    assert response.status_code == 200

    row = runtime.db.query_one(
        "SELECT detail_json FROM audit_logs WHERE action = 'client.logout' ORDER BY id DESC LIMIT 1"
    )
    assert row is not None
    detail = json.loads(row['detail_json'])
    assert detail == {'target': 'workbuddy', 'variant': 'ai'}
    assert 'token' not in row['detail_json'].lower()
    assert 'uid' not in row['detail_json'].lower()


async def test_logout_rejects_unknown_target_locally(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(f'{SIDECAR}/logout').mock(
            return_value=httpx.Response(200, json=LOGOUT_BODY)
        )
        response = await client.post('/api/clients/logout', json={'target': 'sublime'})

    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'
    assert route.call_count == 0


async def test_logout_does_not_touch_local_accounts(client, runtime, seed_account) -> None:
    account = seed_account(access_token='tok-keep-123456')
    before = runtime.store.count()
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/logout').mock(return_value=httpx.Response(200, json=LOGOUT_BODY))
        assert (
            await client.post('/api/clients/logout', json={'target': 'workbuddy'})
        ).status_code == 200

    assert runtime.store.count() == before
    assert runtime.store.get_row(account['id']) is not None
    assert runtime.store.get_secrets(account['id'])['access_token'] == 'tok-keep-123456'
