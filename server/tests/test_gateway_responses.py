"""`POST /v1/responses`：请求映射、标准事件序列、工具往返、usage、错误体。"""
from __future__ import annotations

import json

import httpx
import pytest
import respx

from gateway_helpers import (
    CN_CHAT,
    DONE,
    delta_frame,
    event_names,
    parse_sse_events,
    sse_response,
    usage_frame,
)
from ofa.gateway import responses as responses_mod

BASE = {'model': 'glm-5.2', 'input': 'hi'}


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


def upstream_request(route) -> dict:  # noqa: ANN001
    return json.loads(route.calls[0].request.content)


# ── 请求映射 ─────────────────────────────────────────────
async def test_request_maps_instructions_and_string_input(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0001')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('hi'), DONE))
        await client.post(
            '/v1/responses',
            headers=auth_header(seeded),
            json={**BASE, 'instructions': 'be brief', 'input': 'hello'},
        )
    body = upstream_request(route)
    assert body['messages'][0] == {'role': 'system', 'content': 'be brief'}
    assert body['messages'][1] == {'role': 'user', 'content': 'hello'}
    assert body['stream'] is True


async def test_request_merges_consecutive_function_calls(client, seed_api_key, seed_account) -> None:
    """两个 function_call 必须落在**同一条** assistant 消息里，tool 结果紧随其后。"""
    seed_account(uid='u-resp-0002')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'input': [
            {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '查天气和汇率'}]},
            {'type': 'function_call', 'call_id': 'call_a', 'name': 'weather', 'arguments': '{"city":"SZ"}'},
            {'type': 'function_call', 'call_id': 'call_b', 'name': 'fx', 'arguments': '{"pair":"USDCNY"}'},
            {'type': 'function_call_output', 'call_id': 'call_a', 'output': 'sunny'},
            {'type': 'function_call_output', 'call_id': 'call_b', 'output': '7.1'},
            {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '继续'}]},
        ],
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/responses', headers=auth_header(seeded), json=payload)
    messages = upstream_request(route)['messages']
    assert [item['role'] for item in messages] == ['user', 'assistant', 'tool', 'tool', 'user']
    assert len(messages[1]['tool_calls']) == 2
    assert messages[1]['tool_calls'][0]['id'] == 'call_a'
    assert messages[1]['tool_calls'][1]['function']['name'] == 'fx'
    assert messages[2]['tool_call_id'] == 'call_a'
    assert messages[3]['content'] == '7.1'


async def test_request_converts_flat_tools_and_choice(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0003')
    seeded = seed_api_key()
    payload = {
        **BASE,
        'input': 'go',
        'tools': [
            {'type': 'function', 'name': 'shell', 'description': 'run', 'parameters': {'type': 'object'}},
        ],
        'tool_choice': {'type': 'function', 'name': 'shell'},
        'max_output_tokens': 256,
        'reasoning': {'effort': 'high'},
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/responses', headers=auth_header(seeded), json=payload)
    body = upstream_request(route)
    assert body['tools'][0]['function']['name'] == 'shell'
    assert body['tools'][0]['function']['parameters'] == {'type': 'object'}
    # 上游只认字符串形态的 tool_choice，网关在 prepare_chat_body 里归一成函数名
    assert body['tool_choice'] == 'shell'
    assert body['max_tokens'] == 256
    assert body['reasoning_effort'] == 'high'


async def test_request_message_role_developer_becomes_system(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0004')
    seeded = seed_api_key()
    payload = {**BASE, 'input': [{'type': 'message', 'role': 'developer', 'content': [{'type': 'input_text', 'text': 'rules'}]}]}
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post('/v1/responses', headers=auth_header(seeded), json=payload)
    assert upstream_request(route)['messages'][0]['role'] == 'system'


# ── 流式事件 ─────────────────────────────────────────────
async def test_stream_emits_standard_event_sequence(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0005')
    seeded = seed_api_key()
    chunks = [delta_frame('你'), delta_frame('好'), delta_frame('', finish_reason='stop'), usage_frame(3, 2), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/responses', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    names = event_names(response.content)
    assert names[0] == 'response.created'
    assert names[1] == 'response.in_progress'
    assert 'response.output_item.added' in names
    assert 'response.content_part.added' in names
    assert names.count('response.output_text.delta') == 2
    assert names.index('response.output_text.done') > names.index('response.output_text.delta')
    assert names[-1] == 'response.completed'
    # 每个事件都带 event: 行 + sequence_number
    assert b'event: response.created\ndata: ' in response.content
    for _name, payload in parse_sse_events(response.content):
        assert 'sequence_number' in payload


async def test_stream_text_deltas_are_incremental(client, seed_api_key, seed_account) -> None:
    """逐帧增量：喂第一帧就该拿到 delta，不需要等流结束。"""
    translator = responses_mod.ResponsesStreamTranslator('glm-5.2')
    first = translator.feed(
        {
            'id': 'c1',
            'object': 'chat.completion.chunk',
            'model': 'glm-5.2',
            'choices': [{'index': 0, 'delta': {'content': 'A'}, 'finish_reason': None}],
        }
    )
    names = [json.loads(event.split(b'data: ', 1)[1])['type'] for event in first]
    assert 'response.output_text.delta' in names
    assert 'response.completed' not in names
    second = translator.feed({'choices': [{'index': 0, 'delta': {'content': 'B'}, 'finish_reason': 'stop'}]})
    assert any(b'"delta": "B"' in event for event in second)
    closing = translator.finish()
    assert any(b'response.completed' in event for event in closing)


async def test_stream_function_call_events(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0006')
    seeded = seed_api_key()
    chunks = [
        delta_frame(
            tool_calls=[
                {
                    'index': 0,
                    'id': 'call_1',
                    'type': 'function',
                    'function': {'name': 'get_time', 'arguments': '{"tz":"UTC"}'},
                }
            ]
        ),
        delta_frame('', finish_reason='tool_calls'),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/responses', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    names = event_names(response.content)
    assert 'response.function_call_arguments.delta' in names
    assert 'response.function_call_arguments.done' in names
    events = parse_sse_events(response.content)
    added = next(payload for name, payload in events if name == 'response.output_item.added')
    assert added['item']['type'] == 'function_call'
    assert added['item']['arguments'] == ''  # 必须给空串
    assert added['item']['call_id'] == 'call_1'
    completed = next(payload for name, payload in events if name == 'response.completed')
    assert completed['response']['output'][0]['arguments'] == '{"tz":"UTC"}'
    assert completed['response']['status'] == 'completed'


async def test_stream_completed_carries_usage(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0007')
    seeded = seed_api_key()
    chunks = [delta_frame('x'), delta_frame('', finish_reason='stop'), usage_frame(11, 4), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/responses', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    completed = next(payload for name, payload in parse_sse_events(response.content) if name == 'response.completed')
    usage = completed['response']['usage']
    assert usage['input_tokens'] == 11
    assert usage['output_tokens'] == 4
    assert usage['total_tokens'] == 15
    assert usage['input_tokens_details'] == {'cached_tokens': 0}


async def test_stream_length_maps_to_incomplete(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0008')
    seeded = seed_api_key()
    chunks = [delta_frame('half', finish_reason='length'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/responses', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    names = event_names(response.content)
    assert names[-1] == 'response.incomplete'
    event = parse_sse_events(response.content)[-1][1]
    assert event['response']['incomplete_details'] == {'reason': 'max_output_tokens'}


async def test_reasoning_content_is_not_fabricated(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0009')
    seeded = seed_api_key()
    chunks = [delta_frame(reasoning='思考中'), delta_frame('答案'), delta_frame('', finish_reason='stop'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/responses', headers=auth_header(seeded), json={**BASE, 'stream': True}
        )
    assert b'"type": "reasoning"' not in response.content
    completed = parse_sse_events(response.content)[-1][1]
    assert [item['type'] for item in completed['response']['output']] == ['message']
    assert completed['response']['output'][0]['content'][0]['text'] == '答案'


# ── 非流式 ───────────────────────────────────────────────
async def test_non_stream_returns_json_response_object(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0010')
    seeded = seed_api_key()
    chunks = [delta_frame('Hello'), delta_frame('!'), delta_frame('', finish_reason='stop'), usage_frame(5, 2), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/responses', headers=auth_header(seeded), json=BASE)
    assert response.headers['content-type'].startswith('application/json')
    body = response.json()
    assert body['object'] == 'response'
    assert body['status'] == 'completed'
    assert body['output_text'] == 'Hello!'
    assert body['output'][0]['type'] == 'message'
    assert body['usage']['input_tokens'] == 5


async def test_non_stream_keeps_tool_calls(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0011')
    seeded = seed_api_key()
    chunks = [
        delta_frame(
            tool_calls=[
                {
                    'index': 0,
                    'id': 'call_9',
                    'type': 'function',
                    'function': {'name': 'search', 'arguments': '{"q":"B'},
                }
            ]
        ),
        delta_frame(tool_calls=[{'index': 0, 'function': {'arguments': 'J"}'}}]),
        delta_frame('', finish_reason='tool_calls'),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/responses', headers=auth_header(seeded), json=BASE)
    body = response.json()
    item = body['output'][0]
    assert item['type'] == 'function_call'
    assert item['call_id'] == 'call_9'
    assert item['arguments'] == '{"q":"BJ"}'


# ── 校验与错误体 ─────────────────────────────────────────
async def test_previous_response_id_returns_explicit_400(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0012')
    seeded = seed_api_key()
    response = await client.post(
        '/v1/responses',
        headers=auth_header(seeded),
        json={**BASE, 'input': 'hi', 'previous_response_id': 'resp_abc'},
    )
    assert response.status_code == 400
    error = response.json()['error']
    assert error['code'] == 'previous_response_not_supported'
    assert error['param'] == 'previous_response_id'
    assert 'not supported' in error['message']


async def test_missing_input_returns_400(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/responses', headers=auth_header(seeded), json={'model': 'glm-5.2'}
    )
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'invalid_request'
    assert response.json()['error']['param'] == 'input'


async def test_no_account_returns_openai_error_shape(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post('/v1/responses', headers=auth_header(seeded), json={**BASE, 'input': 'hi'})
    assert response.status_code == 503
    error = response.json()['error']
    assert set(error) == {'message', 'type', 'param', 'code'}
    assert error['code'] == 'no_account_available'


async def test_upstream_rate_limit_maps_to_429(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0013')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=httpx.Response(429, json={'code': 6004, 'msg': 'rate limit'}))
        response = await client.post('/v1/responses', headers=auth_header(seeded), json={**BASE, 'input': 'hi'})
    assert response.status_code == 429
    assert response.json()['error']['type'] == 'rate_limit_error'


async def test_model_allowlist_blocks_responses(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-resp-0014')
    seeded = seed_api_key(model_allowlist=['other'])
    response = await client.post(
        '/v1/responses', headers=auth_header(seeded), json={**BASE, 'input': 'hi'}
    )
    assert response.status_code == 403
    assert response.json()['error']['code'] == 'model_not_allowed'


@pytest.mark.parametrize('bad_input', [42, {'a': 1}])
async def test_input_type_is_validated(client, seed_api_key, bad_input) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/responses', headers=auth_header(seeded), json={**BASE, 'input': bad_input}
    )
    assert response.status_code == 400
