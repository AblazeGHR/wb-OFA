"""`POST /v1/messages` + `/v1/messages/count_tokens`：映射、事件序列、错误体、估算。"""
from __future__ import annotations

import json

import httpx
import respx

from gateway_helpers import (
    CN_CHAT,
    DONE,
    delta_frame,
    event_names,
    frame,
    parse_sse_events,
    sse_response,
    usage_frame,
)

BASE = {'model': 'glm-5.2', 'max_tokens': 512, 'messages': [{'role': 'user', 'content': 'hi'}]}


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


def upstream_request(route) -> dict:  # noqa: ANN001
    return json.loads(route.calls[0].request.content)


# ── 请求映射 ─────────────────────────────────────────────
async def test_request_maps_system_and_text(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0001')
    seeded = seed_api_key()
    payload = {**BASE, 'system': [{'type': 'text', 'text': '你是助手'}]}
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/messages', headers=auth_header(seeded), json=payload)
    body = upstream_request(route)
    assert body['messages'][0] == {'role': 'system', 'content': '你是助手'}
    assert body['messages'][1]['content'] == 'hi'
    assert body['max_tokens'] == 512
    assert body['stream'] is True


async def test_request_tool_use_becomes_tool_calls(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0002')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'messages': [
            {'role': 'user', 'content': '查一下'},
            {
                'role': 'assistant',
                'content': [
                    {'type': 'text', 'text': '我来查'},
                    {'type': 'tool_use', 'id': 'toolu_1', 'name': 'search', 'input': {'q': 'SZ'}},
                ],
            },
        ],
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/messages', headers=auth_header(seeded), json=payload)
    assistant = upstream_request(route)['messages'][1]
    assert assistant['content'] == '我来查'
    assert assistant['tool_calls'][0]['id'] == 'toolu_1'
    assert json.loads(assistant['tool_calls'][0]['function']['arguments']) == {'q': 'SZ'}


async def test_request_tool_result_comes_before_user_text(client, seed_api_key, seed_account) -> None:
    """工具结果必须排在本次普通内容之前（参考实现曾把顺序写反）。"""
    seed_account(uid='u-msg-0003')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'messages': [
            {'role': 'user', 'content': '查天气'},
            {
                'role': 'assistant',
                'content': [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'weather', 'input': {}}],
            },
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': '再总结一下'},
                    {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': '晴 25 度'},
                ],
            },
        ],
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/messages', headers=auth_header(seeded), json=payload)
    messages = upstream_request(route)['messages']
    assert [item['role'] for item in messages] == ['user', 'assistant', 'tool', 'user']
    assert messages[2]['tool_call_id'] == 'toolu_1'
    assert messages[2]['content'] == '晴 25 度'
    assert messages[3]['content'] == '再总结一下'


async def test_request_tool_result_images_are_promoted(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0004')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'messages': [
            {'role': 'user', 'content': '看图'},
            {
                'role': 'assistant',
                'content': [{'type': 'tool_use', 'id': 'toolu_2', 'name': 'shot', 'input': {}}],
            },
            {
                'role': 'user',
                'content': [
                    {
                        'type': 'tool_result',
                        'tool_use_id': 'toolu_2',
                        'content': [
                            {'type': 'text', 'text': '截图'},
                            {
                                'type': 'image',
                                'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'QUJD'},
                            },
                        ],
                    }
                ],
            },
        ],
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/messages', headers=auth_header(seeded), json=payload)
    messages = upstream_request(route)['messages']
    tool_message = next(item for item in messages if item['role'] == 'tool')
    assert tool_message['content'] == '截图'  # 图片不能塞进 tool content
    user_message = messages[-1]
    assert user_message['role'] == 'user'
    assert user_message['content'][0]['type'] == 'image_url'
    assert user_message['content'][0]['image_url']['url'].startswith('data:image/png;base64,')


async def test_request_thinking_history_passes_reasoning_content(client, seed_api_key, seed_account) -> None:
    """客户端给回的 thinking 明文转成 assistant 的 reasoning_content（透传，不新增）。"""
    seed_account(uid='u-msg-0005')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'messages': [
            {'role': 'user', 'content': '想一下'},
            {
                'role': 'assistant',
                'content': [
                    {'type': 'thinking', 'thinking': '先分析'},
                    {'type': 'text', 'text': '结论'},
                ],
            },
        ],
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/messages', headers=auth_header(seeded), json=payload)
    assistant = upstream_request(route)['messages'][1]
    assert assistant['reasoning_content'] == '先分析'
    assert assistant['content'] == '结论'


async def test_request_maps_tools_and_effort(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0006')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'tools': [{'name': 'shell', 'description': 'run', 'input_schema': {'type': 'object'}}],
        'tool_choice': {'type': 'tool', 'name': 'shell'},
        'thinking': {'type': 'enabled', 'budget_tokens': 20000},
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/messages', headers=auth_header(seeded), json=payload)
    body = upstream_request(route)
    assert body['tools'][0]['function']['parameters'] == {'type': 'object'}
    assert body['tool_choice'] == 'shell'  # 归一成函数名（上游只认字符串）
    assert body['reasoning_effort'] == 'high'


# ── 流式事件 ─────────────────────────────────────────────
async def test_stream_event_order_and_blocks(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0007')
    seeded = seed_api_key()
    chunks = [delta_frame('你'), delta_frame('好'), delta_frame('', finish_reason='stop'), usage_frame(9, 3), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/messages', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    names = event_names(response.content)
    assert names[0] == 'message_start'
    assert names[1] == 'content_block_start'
    assert names[2] == 'content_block_delta'
    assert 'content_block_stop' in names
    assert names[-2] == 'message_delta'
    assert names[-1] == 'message_stop'
    assert b'event: message_start\ndata: ' in response.content


async def test_stream_blocks_are_incremental() -> None:
    """逐帧增量：喂第一帧就该有 content_block_delta，不需要等流结束。"""
    from ofa.gateway import anthropic as anthropic_mod

    translator = anthropic_mod.AnthropicStreamTranslator('glm-5.2')
    first = translator.feed(
        {'model': 'glm-5.2', 'choices': [{'index': 0, 'delta': {'content': 'A'}, 'finish_reason': None}]}
    )
    names = [json.loads(event.split(b'data: ', 1)[1])['type'] for event in first]
    assert 'message_start' in names
    assert 'content_block_delta' in names
    assert 'message_stop' not in names
    closing = translator.finish()
    assert any(b'"type": "message_stop"' in event for event in closing)


async def test_stream_tool_use_input_json_delta(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0008')
    seeded = seed_api_key()
    chunks = [
        delta_frame(
            tool_calls=[
                {'index': 0, 'id': 'toolu_9', 'type': 'function', 'function': {'name': 'search', 'arguments': '{"q":'}}
            ]
        ),
        delta_frame(tool_calls=[{'index': 0, 'function': {'arguments': '"SZ"}'}}]),
        delta_frame('', finish_reason='tool_calls'),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/messages', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    events = parse_sse_events(response.content)
    start = next(payload for name, payload in events if name == 'content_block_start')
    assert start['content_block']['type'] == 'tool_use'
    assert start['content_block']['id'] == 'toolu_9'
    deltas = [payload for name, payload in events if name == 'content_block_delta']
    assert deltas[0]['delta'] == {'type': 'input_json_delta', 'partial_json': '{"q":'}
    assert deltas[1]['delta']['partial_json'] == '"SZ"}'
    message_delta = next(payload for name, payload in events if name == 'message_delta')
    assert message_delta['delta']['stop_reason'] == 'tool_use'


async def test_stream_usage_excludes_cached_tokens(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0009')
    seeded = seed_api_key()
    usage = frame(
        {
            'id': 'c1',
            'object': 'chat.completion.chunk',
            'choices': [],
            'usage': {
                'prompt_tokens': 100,
                'completion_tokens': 20,
                'total_tokens': 120,
                'prompt_tokens_details': {'cached_tokens': 30},
            },
        }
    )
    chunks = [delta_frame('x'), delta_frame('', finish_reason='stop'), usage, DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/messages', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    message_delta = next(
        payload for name, payload in parse_sse_events(response.content) if name == 'message_delta'
    )
    usage_out = message_delta['usage']
    # Anthropic 口径 input 不含缓存，缓存单列（相加才等于上游 prompt_tokens）
    assert usage_out['input_tokens'] == 70
    assert usage_out['cache_read_input_tokens'] == 30
    assert usage_out['output_tokens'] == 20


async def test_stream_reasoning_is_dropped_not_fabricated(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0010')
    seeded = seed_api_key()
    chunks = [delta_frame(reasoning='内部推理'), delta_frame('答案'), delta_frame('', finish_reason='stop'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/messages', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    assert b'"type": "thinking"' not in response.content
    assert '内部推理'.encode() not in response.content
    assert runtime.gateway.metrics.snapshot()['notes'].get('thinking_dropped') == 1


# ── 非流式 ───────────────────────────────────────────────
async def test_non_stream_returns_json_message(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0011')
    seeded = seed_api_key()
    chunks = [delta_frame('Hello'), delta_frame('!'), delta_frame('', finish_reason='stop'), usage_frame(4, 2), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/messages', headers=auth_header(seeded), json=BASE)
    assert response.headers['content-type'].startswith('application/json')
    body = response.json()
    assert body['type'] == 'message'
    assert body['role'] == 'assistant'
    assert body['content'] == [{'type': 'text', 'text': 'Hello!'}]
    assert body['stop_reason'] == 'end_turn'
    assert body['usage']['input_tokens'] == 4
    assert body['usage']['output_tokens'] == 2


async def test_non_stream_tool_use_blocks(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0012')
    seeded = seed_api_key()
    chunks = [
        delta_frame(
            tool_calls=[
                {'index': 0, 'id': 'toolu_1', 'type': 'function', 'function': {'name': 'search', 'arguments': '{"q":"SZ"}'}}
            ]
        ),
        delta_frame('', finish_reason='tool_calls'),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/messages', headers=auth_header(seeded), json=BASE)
    body = response.json()
    assert body['stop_reason'] == 'tool_use'
    block = body['content'][0]
    assert block['type'] == 'tool_use'
    assert block['input'] == {'q': 'SZ'}


# ── 错误体 ───────────────────────────────────────────────
async def test_error_body_is_anthropic_shape(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post('/v1/messages', headers=auth_header(seeded), json=BASE)
    assert response.status_code == 503
    body = response.json()
    assert body['type'] == 'error'
    assert body['error']['type'] == 'overloaded_error'
    assert 'message' in body['error']


async def test_missing_api_key_is_anthropic_shape(client) -> None:
    response = await client.post('/v1/messages', json=BASE)
    assert response.status_code == 401
    assert response.json()['type'] == 'error'
    assert response.json()['error']['type'] == 'authentication_error'


async def test_rate_limit_maps_to_anthropic_429(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-msg-0013')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=httpx.Response(429, json={'code': 6004, 'msg': 'rate limit'}))
        response = await client.post('/v1/messages', headers=auth_header(seeded), json=BASE)
    assert response.status_code == 429
    assert response.json()['error']['type'] == 'rate_limit_error'


async def test_messages_requires_messages_field(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/messages', headers=auth_header(seeded), json={'model': 'glm-5.2', 'max_tokens': 10}
    )
    assert response.status_code == 400
    assert response.json()['error']['type'] == 'invalid_request_error'


# ── count_tokens ─────────────────────────────────────────
async def test_count_tokens_returns_marked_estimate(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/messages/count_tokens',
        headers=auth_header(seeded),
        json={**BASE, 'system': '你是助手', 'tools': [{'name': 'shell', 'input_schema': {'type': 'object'}}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body['input_tokens'] > 0  # 不能返回 0 冒充真实
    assert body['estimated'] is True
    assert response.headers['X-OFA-Token-Estimate'] == '1'


async def test_count_tokens_cjk_costs_more_than_ascii(client, seed_api_key) -> None:
    seeded = seed_api_key()
    ascii_response = await client.post(
        '/v1/messages/count_tokens',
        headers=auth_header(seeded),
        json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'a' * 400}]},
    )
    cjk_response = await client.post(
        '/v1/messages/count_tokens',
        headers=auth_header(seeded),
        json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': '汉' * 400}]},
    )
    ascii_tokens = ascii_response.json()['input_tokens']
    cjk_tokens = cjk_response.json()['input_tokens']
    assert cjk_tokens > ascii_tokens * 2


async def test_count_tokens_requires_model(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/messages/count_tokens',
        headers=auth_header(seeded),
        json={'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 400
    assert response.json()['error']['type'] == 'invalid_request_error'


async def test_count_tokens_applies_model_allowlist(client, seed_api_key) -> None:
    seeded = seed_api_key(model_allowlist=['kimi-k3'])
    response = await client.post(
        '/v1/messages/count_tokens',
        headers=auth_header(seeded),
        json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 403
    assert response.json()['error']['type'] == 'permission_error'
