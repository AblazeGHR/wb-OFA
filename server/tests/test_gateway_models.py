"""`GET /v1/models`：上游优先、静态回退、缓存、白名单过滤。"""
from __future__ import annotations

import httpx
import respx

from gateway_helpers import CN_MODELS, CN_V3, json_error

UPSTREAM_PAYLOAD = {
    'code': 0,
    'data': {
        'models': [
            {'id': 'glm-5.2', 'name': 'GLM 5.2', 'maxInputTokens': 1_000_000, 'maxOutputTokens': 131_072},
            {'id': 'kimi-k3', 'name': 'Kimi K3', 'maxInputTokens': 1_048_576, 'maxOutputTokens': 131_072},
        ],
        'agents': [{'name': 'cli', 'models': ['glm-5.2', 'kimi-k3']}],
    },
}


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


async def test_models_from_upstream(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-models-0001')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=httpx.Response(200, json=UPSTREAM_PAYLOAD))
        response = await client.get('/v1/models', headers=auth_header(seeded))
    assert response.status_code == 200
    body = response.json()
    assert body['object'] == 'list'
    assert body['source'] == 'upstream'
    assert [item['id'] for item in body['data']] == ['glm-5.2', 'kimi-k3']
    first = body['data'][0]
    assert first['object'] == 'model'
    assert first['owned_by'] == 'workbuddy'
    assert first['source'] == 'upstream'
    assert first['context_window'] == 1_000_000


async def test_models_falls_back_to_static(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-models-0002')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=json_error(404, {'code': 404}))
        mock.get(CN_V3).mock(return_value=json_error(500, {'code': 500}))
        response = await client.get('/v1/models', headers=auth_header(seeded))
    body = response.json()
    assert response.status_code == 200
    assert body['source'] == 'static'
    ids = [item['id'] for item in body['data']]
    assert 'glm-5.2' in ids
    assert all(item['source'] == 'static' for item in body['data'])


async def test_models_static_when_no_account(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.get('/v1/models', headers=auth_header(seeded))
    assert response.status_code == 200
    assert response.json()['source'] == 'static'


async def test_models_cache_avoids_repeat_probe(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-models-0003')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(CN_MODELS).mock(return_value=httpx.Response(200, json=UPSTREAM_PAYLOAD))
        await client.get('/v1/models', headers=auth_header(seeded))
        await client.get('/v1/models', headers=auth_header(seeded))
    assert len(route.calls) == 1


async def test_models_filtered_by_key_allowlist(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-models-0004')
    seeded = seed_api_key(model_allowlist=['kimi-k3'])
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=httpx.Response(200, json=UPSTREAM_PAYLOAD))
        response = await client.get('/v1/models', headers=auth_header(seeded))
    assert [item['id'] for item in response.json()['data']] == ['kimi-k3']


async def test_models_probe_failure_does_not_cool_account(client, runtime, seed_api_key, seed_account) -> None:
    """目录端点缺失（404）是端点级问题，不能把账号冷却掉。"""
    seed_account(uid='u-models-0006')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=json_error(404, {'code': 404}))
        mock.get(CN_V3).mock(return_value=json_error(404, {'code': 404}))
        await client.get('/v1/models', headers=auth_header(seeded))
    assert runtime.gateway.pool.snapshot()['cooling'] == {}


async def test_models_variant_limited_key_only_probes_that_realm(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-models-0005', variant='ai')
    seeded = seed_api_key(variant_limit='ai')
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get('https://www.workbuddy.ai/v2/enterprises/personal/models').mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'models': [{'id': 'gpt-5.5'}]}})
        )
        cn_route = mock.get(CN_MODELS).mock(return_value=json_error(500, {'code': 500}))
        response = await client.get('/v1/models', headers=auth_header(seeded))
    assert [item['id'] for item in response.json()['data']] == ['gpt-5.5']
    assert len(route.calls) == 1
    assert len(cn_route.calls) == 0
