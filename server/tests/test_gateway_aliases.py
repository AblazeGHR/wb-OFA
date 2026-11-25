"""模型别名：/v1 入口解析、响应头、日志记真实模型、/v1/models 追加别名条目。"""
from __future__ import annotations

import json

import httpx
import respx

from gateway_helpers import CN_CHAT, DONE, delta_frame, sse_response


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


def set_aliases(runtime, aliases: dict[str, str]) -> None:
    runtime.gateway.prefs.update({'modelAliases': aliases})


def upstream_body(route) -> dict:  # noqa: ANN001
    return json.loads(route.calls[0].request.content)


async def test_chat_alias_is_resolved_and_reported(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0001')
    seeded = seed_api_key()
    set_aliases(runtime, {'fast': 'glm-5.2'})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        response = await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'fast', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert response.status_code == 200
    assert upstream_body(route)['model'] == 'glm-5.2'  # 出站用真实模型
    assert response.headers['X-OFA-Model-Alias'] == 'fast'
    logged = runtime.gateway.logs.recent(limit=1)[0]
    assert logged['model'] == 'glm-5.2'  # 日志只记真实模型


async def test_responses_alias_header_on_non_stream(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0002')
    seeded = seed_api_key()
    set_aliases(runtime, {'smart': 'kimi-k3'})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), delta_frame('', finish_reason='stop'), DONE))
        response = await client.post(
            '/v1/responses', headers=auth_header(seeded), json={'model': 'smart', 'input': 'hi'}
        )
    assert response.status_code == 200
    assert upstream_body(route)['model'] == 'kimi-k3'
    assert response.headers['X-OFA-Model-Alias'] == 'smart'
    assert response.json()['model'] == 'kimi-k3'


async def test_messages_alias_resolution(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0003')
    seeded = seed_api_key()
    set_aliases(runtime, {'chatty': 'glm-5.3'})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        response = await client.post(
            '/v1/messages',
            headers=auth_header(seeded),
            json={'model': 'chatty', 'max_tokens': 16, 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert response.status_code == 200
    assert upstream_body(route)['model'] == 'glm-5.3'
    assert response.headers['X-OFA-Model-Alias'] == 'chatty'


async def test_models_lists_alias_entries(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0004')
    seeded = seed_api_key()
    set_aliases(runtime, {'fast': 'glm-5.2', 'cheap': 'kimi-k2.6'})
    with respx.mock(assert_all_called=False) as mock:
        mock.get('https://copilot.tencent.com/console/enterprises/personal/models').mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'models': [{'id': 'glm-5.2'}]}})
        )
        response = await client.get('/v1/models', headers=auth_header(seeded))
    data = response.json()['data']
    by_id = {item['id']: item for item in data}
    assert by_id['fast']['source'] == 'alias'
    assert by_id['fast']['target'] == 'glm-5.2'
    assert by_id['cheap']['target'] == 'kimi-k2.6'
    # 真实模型条目保持原样
    assert by_id['glm-5.2']['source'] != 'alias'


async def test_real_model_wins_when_alias_conflicts(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0005')
    seeded = seed_api_key()
    # 别名与一个真实模型同名：列表里只保留真实模型条目
    set_aliases(runtime, {'glm-5.2': 'kimi-k3'})
    with respx.mock(assert_all_called=False) as mock:
        mock.get('https://copilot.tencent.com/console/enterprises/personal/models').mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'models': [{'id': 'glm-5.2'}, {'id': 'kimi-k3'}]}})
        )
        response = await client.get('/v1/models', headers=auth_header(seeded))
    entries = [item for item in response.json()['data'] if item['id'] == 'glm-5.2']
    assert len(entries) == 1
    assert entries[0]['source'] != 'alias'
    assert 'target' not in entries[0]


async def test_alias_rejected_when_neither_name_allowed(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0006')
    seeded = seed_api_key(model_allowlist=['kimi-k3'])
    set_aliases(runtime, {'fast': 'glm-5.2'})
    response = await client.post(
        '/v1/chat/completions',
        headers=auth_header(seeded),
        json={'model': 'fast', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 403
    assert response.json()['error']['code'] == 'model_not_allowed'


async def test_alias_allowed_when_target_in_allowlist(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0007')
    seeded = seed_api_key(model_allowlist=['glm-5.2'])
    set_aliases(runtime, {'fast': 'glm-5.2'})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        response = await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'fast', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert response.status_code == 200
    assert upstream_body(route)['model'] == 'glm-5.2'


async def test_unknown_model_passes_through_without_header(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0008')
    seeded = seed_api_key()
    set_aliases(runtime, {'fast': 'glm-5.2'})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        response = await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'some-new-model', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert upstream_body(route)['model'] == 'some-new-model'
    assert 'x-ofa-model-alias' not in {key.lower() for key in response.headers}


async def test_models_filters_aliases_by_allowlist(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-alias-0009')
    seeded = seed_api_key(model_allowlist=['glm-5.2'])
    set_aliases(runtime, {'fast': 'glm-5.2', 'other': 'kimi-k3'})
    with respx.mock(assert_all_called=False) as mock:
        mock.get('https://copilot.tencent.com/console/enterprises/personal/models').mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'models': [{'id': 'glm-5.2'}]}})
        )
        response = await client.get('/v1/models', headers=auth_header(seeded))
    ids = [item['id'] for item in response.json()['data']]
    assert 'fast' in ids  # 目标被允许 → 别名可见
    assert 'other' not in ids


async def test_count_tokens_accepts_alias(client, runtime, seed_api_key) -> None:
    seeded = seed_api_key(model_allowlist=['glm-5.2'])
    set_aliases(runtime, {'fast': 'glm-5.2'})
    response = await client.post(
        '/v1/messages/count_tokens',
        headers=auth_header(seeded),
        json={'model': 'fast', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 200
    assert response.json()['input_tokens'] > 0
