"""密钥校验：401/403/429 与 OpenAI 错误体形状。"""
from __future__ import annotations

from conftest import async_client


def assert_openai_error(body: dict, code: str) -> None:
    error = body['error']
    assert set(error) == {'message', 'type', 'param', 'code'}
    assert error['code'] == code
    assert error['message']


async def test_missing_key_returns_401(client) -> None:
    response = await client.get('/v1/models')
    assert response.status_code == 401
    assert_openai_error(response.json(), 'invalid_api_key')
    assert response.json()['error']['type'] == 'invalid_request_error'


async def test_unknown_key_returns_401(client) -> None:
    response = await client.get('/v1/models', headers={'Authorization': 'Bearer sk-not-exist'})
    assert response.status_code == 401
    assert_openai_error(response.json(), 'invalid_api_key')


async def test_disabled_key_returns_401(client, seed_api_key) -> None:
    seeded = seed_api_key(disabled=True)
    response = await client.get('/v1/models', headers={'Authorization': f'Bearer {seeded["key"]}'})
    assert response.status_code == 401
    assert 'disabled' in response.json()['error']['message'].lower()


async def test_expired_key_returns_401(client, seed_expired_key) -> None:
    seeded = seed_expired_key()
    response = await client.get('/v1/models', headers={'Authorization': f'Bearer {seeded["key"]}'})
    assert response.status_code == 401
    assert 'expired' in response.json()['error']['message'].lower()


async def test_key_via_x_api_key_header(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.get('/v1/models', headers={'x-api-key': seeded['key']})
    assert response.status_code == 200


async def test_ip_allowlist_blocks_other_ip(app, seed_api_key) -> None:
    seeded = seed_api_key(ip_allowlist=['10.1.2.3'])
    async with async_client(app, host='10.9.9.9') as client:
        response = await client.get('/v1/models', headers={'Authorization': f'Bearer {seeded["key"]}'})
    assert response.status_code == 403
    assert_openai_error(response.json(), 'ip_not_allowed')
    assert response.json()['error']['type'] == 'permission_error'


async def test_ip_allowlist_accepts_cidr(app, seed_api_key) -> None:
    seeded = seed_api_key(ip_allowlist=['10.1.0.0/16'])
    async with async_client(app, host='10.1.2.3') as client:
        response = await client.get('/v1/models', headers={'Authorization': f'Bearer {seeded["key"]}'})
    assert response.status_code == 200


async def test_max_ips_blocks_third_ip(app, seed_api_key) -> None:
    seeded = seed_api_key(max_ips=1)
    headers = {'Authorization': f'Bearer {seeded["key"]}'}
    async with async_client(app, host='10.0.0.1') as client:
        assert (await client.get('/v1/models', headers=headers)).status_code == 200
    async with async_client(app, host='10.0.0.2') as client:
        second = await client.get('/v1/models', headers=headers)
    assert second.status_code == 403
    assert second.json()['error']['code'] == 'ip_not_allowed'


async def test_quota_exhausted_returns_429(client, seed_api_key) -> None:
    seeded = seed_api_key(token_quota=100, tokens_used=100)
    response = await client.post(
        '/v1/chat/completions',
        headers={'Authorization': f'Bearer {seeded["key"]}'},
        json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 429
    body = response.json()
    assert_openai_error(body, 'insufficient_quota')
    assert body['error']['type'] == 'insufficient_quota'


async def test_model_allowlist_returns_403(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-auth-0001')
    seeded = seed_api_key(model_allowlist=['kimi-k3'])
    response = await client.post(
        '/v1/chat/completions',
        headers={'Authorization': f'Bearer {seeded["key"]}'},
        json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 403
    assert_openai_error(response.json(), 'model_not_allowed')


async def test_variant_limit_without_matching_account_returns_403(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-auth-0002', variant='cn')
    seeded = seed_api_key(variant_limit='ai')
    response = await client.post(
        '/v1/chat/completions',
        headers={'Authorization': f'Bearer {seeded["key"]}'},
        json={'model': 'gpt-5.5', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 403
    body = response.json()
    assert body['error']['code'] == 'variant_not_allowed'


async def test_unknown_v1_path_returns_openai_error(client) -> None:
    response = await client.get('/v1/does-not-exist')
    assert response.status_code == 404
    error = response.json()['error']
    assert error['type'] == 'invalid_request_error'
    assert error['code'] == 'not_found'
    assert set(error) == {'message', 'type', 'param', 'code'}


async def test_admin_token_is_accepted_for_gateway(make_app, settings) -> None:
    """未建密钥时，`OFA_ADMIN_TOKEN` 可当网关密钥自测（CRUD 补齐前的通道）。"""
    from dataclasses import replace

    admin_settings = replace(
        settings, data_dir=settings.data_dir / 'admin', admin_token='admin-token-for-test'
    )
    app, _runtime = make_app(admin_settings)
    async with async_client(app) as client:
        ok = await client.get('/v1/models', headers={'Authorization': 'Bearer admin-token-for-test'})
        bad = await client.get('/v1/models', headers={'Authorization': 'Bearer wrong-token'})
    assert ok.status_code == 200
    assert ok.json()['source'] == 'static'
    assert bad.status_code == 401
