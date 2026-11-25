"""`POST /v1/chat/completions`：流式透传、非流式聚合、换号、401 刷新、埋点。"""
from __future__ import annotations

import json

import httpx
import respx

from gateway_helpers import CN_CHAT, CN_REFRESH, DONE, delta_frame, sse_response, usage_frame

CHAT_BODY = {'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]}


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


async def test_stream_passthrough_content(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-chat-0001', access_token='tok-a')
    seeded = seed_api_key()
    chunks = [
        delta_frame('你好'),
        delta_frame('，世界'),
        delta_frame('', finish_reason='stop'),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={**CHAT_BODY, 'stream': True},
        )
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert response.content == b''.join(chunks)  # 逐字节原样透传
    request_payload = json.loads(route.calls[0].request.content)
    assert request_payload['stream'] is True


async def test_stream_passthrough_tool_calls(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-chat-tool')
    seeded = seed_api_key()
    tool_chunk = delta_frame(
        tool_calls=[
            {
                'index': 0,
                'id': 'call_1',
                'type': 'function',
                'function': {'name': 'get_time', 'arguments': '{"tz":"UTC"}'},
            }
        ]
    )
    chunks = [tool_chunk, delta_frame('', finish_reason='tool_calls'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/chat/completions', headers=auth_header(seeded), json={**CHAT_BODY, 'stream': True}
        )
    assert response.content == b''.join(chunks)
    assert b'"tool_calls"' in response.content
    assert b'get_time' in response.content


async def test_stream_passthrough_reasoning_content(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-chat-reason')
    seeded = seed_api_key()
    chunks = [delta_frame(reasoning='先想一下'), delta_frame('答案'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post(
            '/v1/chat/completions', headers=auth_header(seeded), json={**CHAT_BODY, 'stream': True}
        )
    assert response.content == b''.join(chunks)
    assert 'reasoning_content'.encode() in response.content


async def test_non_stream_aggregates_content_and_usage(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-chat-agg')
    seeded = seed_api_key()
    chunks = [
        delta_frame('Hello'),
        delta_frame(', world'),
        delta_frame('', finish_reason='stop'),
        usage_frame(prompt=9, completion=4),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 200
    body = response.json()
    assert body['object'] == 'chat.completion'
    assert body['model'] == 'glm-5.2'
    message = body['choices'][0]['message']
    assert message['role'] == 'assistant'
    assert message['content'] == 'Hello, world'
    assert body['choices'][0]['finish_reason'] == 'stop'
    assert body['usage']['total_tokens'] == 13
    # 上游始终以流式被调用（上游拒绝非流式）
    assert json.loads(route.calls[0].request.content)['stream'] is True


async def test_non_stream_aggregates_tool_calls(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-chat-toolagg')
    seeded = seed_api_key()
    chunks = [
        delta_frame(
            tool_calls=[
                {'index': 0, 'id': 'call_9', 'type': 'function', 'function': {'name': 'search', 'arguments': '{"q":"Bei'}}
            ]
        ),
        delta_frame(tool_calls=[{'index': 0, 'function': {'arguments': 'jing"}'}}]),
        delta_frame('', finish_reason='tool_calls'),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    body = response.json()
    calls = body['choices'][0]['message']['tool_calls']
    assert len(calls) == 1
    assert calls[0]['id'] == 'call_9'
    assert calls[0]['function']['name'] == 'search'
    assert calls[0]['function']['arguments'] == '{"q":"Beijing"}'
    assert body['choices'][0]['finish_reason'] == 'tool_calls'


async def test_non_stream_keeps_reasoning_content(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-chat-reasonagg')
    seeded = seed_api_key()
    chunks = [delta_frame(reasoning='思考'), delta_frame('回答'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    message = response.json()['choices'][0]['message']
    assert message['content'] == '回答'
    assert message['reasoning_content'] == '思考'


async def test_failover_on_soft_rate_then_success(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-fail-0001', access_token='tok-first')
    seed_account(uid='u-fail-0002', access_token='tok-second')
    seeded = seed_api_key()
    seen: list[str] = []

    def responder(request: httpx.Request) -> httpx.Response:
        token = request.headers.get('authorization', '')
        seen.append(token)
        if len(seen) == 1:  # 第一次出站必然限流，验证会换下一个号
            return httpx.Response(429, headers={'retry-after': '3'}, json={'code': 6004, 'msg': 'rate limit'})
        return sse_response(delta_frame('ok'), DONE)

    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(side_effect=responder)
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 200
    assert len(seen) == 2
    assert len(set(seen)) == 2  # 换了号
    pool = client._transport.app.state.runtime.gateway.pool  # noqa: SLF001
    assert pool.snapshot()['cooling']  # 第一个号已被冷却


async def test_failover_exhausted_returns_429(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-fail-only')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(
            return_value=httpx.Response(429, json={'code': 6004, 'msg': 'rate limit exceeded'})
        )
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 429
    error = response.json()['error']
    assert error['type'] == 'rate_limit_error'
    assert error['code'] == 'rate_limit_exceeded'
    assert len(route.calls) == 1  # 只有一个号，不会对同一个号重试


async def test_401_refreshes_token_and_retries(client, runtime, seed_api_key, seed_account) -> None:
    account = seed_account(uid='u-refresh-0001', access_token='tok-old', refresh_token='rt-old')
    seeded = seed_api_key()
    calls: list[str] = []

    def chat_responder(request: httpx.Request) -> httpx.Response:
        token = request.headers.get('authorization', '')
        calls.append(token)
        if token.endswith('tok-old'):
            return httpx.Response(401, json={'code': 401, 'msg': 'token expired'})
        return sse_response(delta_frame('refreshed'), DONE)

    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(side_effect=chat_responder)
        route = mock.post(CN_REFRESH).mock(
            return_value=httpx.Response(
                200,
                json={'code': 0, 'data': {'accessToken': 'tok-new', 'refreshToken': 'rt-new', 'expiresIn': 3600}},
            )
        )
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)

    assert response.status_code == 200
    assert calls[-1].endswith('tok-new')
    assert len(route.calls) == 1
    secrets = runtime.store.get_secrets(account['id'])
    assert secrets is not None
    assert secrets['access_token'] == 'tok-new'
    assert secrets['refresh_token'] == 'rt-new'
    row = runtime.store.get_row(account['id'])
    assert row['token_expires_at'] is not None


async def test_401_without_refresh_token_marks_need_relogin(client, runtime, seed_api_key, seed_account) -> None:
    account = seed_account(uid='u-refresh-fail', access_token='tok-only')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(401, json={'code': 12153, 'msg': 'Offline user session not found'})
        )
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'no_account_available'
    assert runtime.store.get_row(account['id'])['status'] == 'need_relogin'


async def test_request_level_error_is_not_retried(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-req-0001')
    seed_account(uid='u-req-0002')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(
            return_value=httpx.Response(400, json={'code': 11115, 'msg': 'prompt is too long'})
        )
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'context_length_exceeded'
    assert len(route.calls) == 1  # 上下文超限换号也没用，不重试


async def test_missing_model_returns_400(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/chat/completions', headers=auth_header(seeded), json={'messages': [{'role': 'user', 'content': 'x'}]}
    )
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'invalid_request'
    assert response.json()['error']['param'] == 'model'


async def test_invalid_json_returns_400(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/chat/completions',
        headers={**auth_header(seeded), 'content-type': 'application/json'},
        content=b'{not json',
    )
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'invalid_request'


async def test_no_account_returns_503(client, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 503
    body = response.json()['error']
    assert body['code'] == 'no_account_available'
    assert body['type'] == 'service_unavailable'


async def test_metrics_capture_first_token_and_total(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-metrics-0001')
    seeded = seed_api_key()
    chunks = [delta_frame('x'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post('/v1/chat/completions', headers=auth_header(seeded), json={**CHAT_BODY, 'stream': True})
    snapshot = runtime.gateway.metrics.snapshot()
    assert snapshot['requests'] == 1
    assert snapshot['streams'] == 1
    assert snapshot['firstTokenMs']['count'] == 1
    assert snapshot['totalMs']['count'] == 1


async def test_stream_usage_updates_key_tokens(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-usage-0001')
    seeded = seed_api_key()
    chunks = [delta_frame('x'), usage_frame(prompt=5, completion=6), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post('/v1/chat/completions', headers=auth_header(seeded), json={**CHAT_BODY, 'stream': True})
    used = runtime.db.scalar('SELECT tokens_used FROM api_keys WHERE id = ?', (seeded['id'],))
    assert used == 11


async def test_stream_abort_emits_error_frame(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-abort-0001')
    seeded = seed_api_key()

    class ExplodingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield delta_frame('partial')
            raise httpx.ReadError('connection reset')

    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=ExplodingStream())
        )
        response = await client.post(
            '/v1/chat/completions', headers=auth_header(seeded), json={**CHAT_BODY, 'stream': True}
        )
    assert response.status_code == 200
    assert b'partial' in response.content
    assert b'upstream_stream_aborted' in response.content
    assert response.content.rstrip().endswith(b'data: [DONE]')


async def test_session_header_is_stable_across_turns(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-session-0001')
    seed_account(uid='u-session-0002')
    seeded = seed_api_key()
    conversation_ids: list[str] = []

    def responder(request: httpx.Request) -> httpx.Response:
        conversation_ids.append(request.headers.get('x-conversation-id', ''))
        return sse_response(delta_frame('ok'), DONE)

    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(side_effect=responder)
        for _ in range(2):
            await client.post(
                '/v1/chat/completions',
                headers=auth_header(seeded),
                json={**CHAT_BODY, 'stream': True},
            )
    assert len(set(conversation_ids)) == 1
    assert conversation_ids[0].startswith('ofa-')


async def test_upstream_envelope_error_is_mapped(client, seed_api_key, seed_account) -> None:
    seed_account(uid='u-env-0001')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(400, json={'code': 11101, 'msg': 'Unmarshal chat params failed'})
        )
        response = await client.post('/v1/chat/completions', headers=auth_header(seeded), json=CHAT_BODY)
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'invalid_request'
