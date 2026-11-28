"""单端探测代理：五端透传、未知 target 本地 422、sidecar 错误映射。"""
from __future__ import annotations

import httpx
import pytest
import respx

from tests.test_api_switch import SIDECAR, _uid_hash, sidecar_down, sidecar_up

TARGETS = ('workbuddy', 'ide', 'cli', 'vscode', 'jetbrains')


def client_body(target: str) -> dict:
    return {
        'client': {
            'target': target,
            'installed': True,
            'running': False,
            'runningKnown': True,
            'accountId': None,
            'version': '5.5.3',
            'supported': True,
            'detail': {'marker': f'{target}-detail'},
        }
    }


@pytest.mark.parametrize('target', TARGETS)
async def test_client_probe_passthrough_all_targets(client, target: str) -> None:
    body = client_body(target)
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/clients/{target}').mock(
            return_value=httpx.Response(200, json=body)
        )
        response = await client.get(f'/api/clients/{target}')

    assert response.status_code == 200
    assert response.json() == body
    assert route.call_count == 1
    # 只加头，不把任何 token 写进响应
    assert 'token' not in response.text.lower()


async def test_client_probe_unknown_target_is_local_422(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.get(f'{SIDECAR}/clients/sublime').mock(
            return_value=httpx.Response(200, json=client_body('sublime'))
        )
        response = await client.get('/api/clients/sublime')

    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'
    assert route.call_count == 0


async def test_client_probe_sidecar_400_maps_to_422(client) -> None:
    error = {'error': {'code': 'invalid_request', 'message': 'unknown target'}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients/cli').mock(return_value=httpx.Response(400, json=error))
        response = await client.get('/api/clients/cli')

    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


async def test_client_probe_sidecar_401_maps_via_existing_rules(client) -> None:
    error = {'error': {'code': 'unauthorized', 'message': 'bad sidecar token'}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients/ide').mock(return_value=httpx.Response(401, json=error))
        response = await client.get('/api/clients/ide')

    assert response.status_code == 502
    assert response.json()['error']['code'] == 'unauthorized'


async def test_client_probe_sidecar_503_maps_to_502(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients/vscode').mock(
            return_value=httpx.Response(503, json={'error': {'code': 'io_error', 'message': '忙'}})
        )
        response = await client.get('/api/clients/vscode')

    assert response.status_code == 502
    assert response.json()['error']['code'] == 'io_error'


async def test_client_probe_sidecar_unavailable_returns_503(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_down(mock)
        mock.get(f'{SIDECAR}/clients/jetbrains').mock(side_effect=httpx.ConnectError('refused'))
        response = await client.get('/api/clients/jetbrains')

    assert response.status_code == 503
    assert response.json()['error']['code'] == 'sidecar_unavailable'


async def test_client_probe_malformed_payload_returns_502(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients/cli').mock(
            return_value=httpx.Response(200, json={'client': 'not-an-object'})
        )
        response = await client.get('/api/clients/cli')

    assert response.status_code == 502
    assert response.json()['error']['code'] == 'sidecar_error'


async def test_client_probe_does_not_leak_tokens(client) -> None:
    body = client_body('workbuddy')
    body['client']['detail'] = {'settingsPath': 'C:/Users/x/.workbuddy'}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients/workbuddy').mock(
            return_value=httpx.Response(200, json=body)
        )
        response = await client.get('/api/clients/workbuddy')

    text = response.text
    assert 'accessToken' not in text
    assert 'refreshToken' not in text
    assert 'Bearer ' not in text

async def test_client_probe_maps_accounts_and_hides_uid_hash(client, seed_account) -> None:
    account = seed_account(uid='u-11111111', variant='cn', nickname='国内号')
    body = client_body('workbuddy')
    body['client']['accountIds'] = []
    body['client']['accounts'] = [
        {'variant': 'cn', 'uidHash': _uid_hash('cn', 'u-11111111')},
        {'variant': 'cn', 'uidHash': _uid_hash('cn', 'u-99999999')},
    ]
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients/workbuddy').mock(
            return_value=httpx.Response(200, json=body)
        )
        response = await client.get('/api/clients/workbuddy')

    assert response.status_code == 200
    item = response.json()['client']
    assert item['accountIds'] == [account['id']]
    assert item['accountId'] == account['id']
    assert 'accounts' not in item
    assert 'uidHash' not in response.text
