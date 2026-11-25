"""上游客户端：请求形状、SSE 逐块透传、错误分类、token 刷新、模型目录。"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from ofa.gateway import upstream as gw
from ofa.gateway.upstream import UpstreamClient, UpstreamFailure

from gateway_helpers import (
    AI_MODELS,
    CN_CHAT,
    CN_MODELS,
    CN_REFRESH,
    CN_V3,
    json_error,
    sse_response,
)

SECRETS = {'access_token': 'tok-access-1', 'refresh_token': 'tok-refresh-1', 'uid': 'u-1', 'domain': ''}
BODY = {'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]}


@pytest.fixture
async def client(settings):
    instance = UpstreamClient(settings)
    try:
        yield instance
    finally:
        await instance.aclose()


async def test_chat_headers_and_body_rewrite(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(b'data: [DONE]\n\n'))
        stream = await client.open_chat(
            variant='cn', secrets=SECRETS, body=BODY, conversation_id='conv-1', client_ip='127.0.0.1'
        )
        await stream.aclose()

    request = route.calls[0].request
    assert request.headers['authorization'] == 'Bearer tok-access-1'
    assert request.headers['accept'] == 'application/json, text/event-stream'
    assert request.headers['accept-encoding'] == 'identity'
    assert request.headers['x-user-id'] == 'u-1'
    assert request.headers['x-no-enterprise-id'] == '1'
    assert request.headers['x-no-department-info'] == '1'
    assert request.headers['x-conversation-id'] == 'conv-1'
    assert request.headers['x-conversation-request-id'] == 'conv-1'
    assert request.headers['x-b3-sampled'] == '1'
    assert 'x-refresh-token' not in {key.lower() for key in request.headers}
    payload = json.loads(request.content)
    assert payload['stream'] is True
    assert payload['stream_options'] == {'include_usage': True}


async def test_chat_stream_yields_chunks_without_buffering(client) -> None:
    """核心约束：逐块产出，绝不等响应结束再回放。"""

    class GatedStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.gate = asyncio.Event()
            self.second_produced = False

        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
            await self.gate.wait()
            self.second_produced = True
            yield b'data: {"choices":[{"delta":{"content":"b"}}]}\n\n'
            yield b'data: [DONE]\n\n'

    gated = GatedStream()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=gated)
        )
        stream = await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
        iterator = stream.iter_bytes().__aiter__()
        first = await iterator.__anext__()
        assert first.startswith(b'data: {"choices"')
        # 第二块还没被放行，说明第一块是「读到就产出」而不是先攒到最后
        assert gated.second_produced is False
        gated.gate.set()
        second = await iterator.__anext__()
        assert b'"content":"b"' in second.replace(b' ', b'')
        await stream.aclose()


async def test_chat_error_maps_to_soft_rate(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(
                429,
                headers={'retry-after': '17'},
                json={'code': 6004, 'msg': 'rate limit exceeded'},
            )
        )
        with pytest.raises(UpstreamFailure) as excinfo:
            await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
    failure = excinfo.value
    assert failure.kind == gw.KIND_SOFT_RATE
    assert failure.retry_after == 17.0
    assert not failure.is_request_level


async def test_chat_402_is_hard_credit(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=json_error(402, {'code': 14018, 'msg': 'credits exhausted'}))
        with pytest.raises(UpstreamFailure) as excinfo:
            await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
    assert excinfo.value.kind == gw.KIND_HARD_CREDIT


async def test_chat_401_session_dead_marker(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=json_error(401, {'code': 12153, 'msg': 'Offline user session not found'})
        )
        with pytest.raises(UpstreamFailure) as excinfo:
            await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
    assert excinfo.value.kind == gw.KIND_SESSION_DEAD


async def test_chat_400_prompt_too_long_is_request_level(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=json_error(400, {'code': 11115, 'msg': 'prompt is too long'})
        )
        with pytest.raises(UpstreamFailure) as excinfo:
            await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
    failure = excinfo.value
    assert failure.kind == gw.KIND_PROMPT_TOO_LONG
    assert failure.is_request_level


def test_classify_prefers_status_over_credit_words() -> None:
    # 429 body 里的「额度不足」不能把账号硬冷却
    assert gw.classify(429, '额度不足') == gw.KIND_SOFT_RATE
    assert gw.classify(403, '{"code": 11140, "msg": "request illegal"}') == gw.KIND_ACCOUNT_FAULT
    assert gw.classify(400, '{"code": 11102, "msg": "model not found"}') == gw.KIND_MODEL_BLOCKED
    assert gw.classify(500, 'oops') == gw.KIND_SERVER
    assert gw.classify(200, '{"choices": []}') == gw.KIND_NONE


def test_prepare_body_normalizes_tool_choice_and_roles() -> None:
    body = gw.prepare_chat_body(
        {
            'model': 'glm-5.2',
            'messages': [{'role': 'developer', 'content': 'be nice'}, {'role': 'user', 'content': 'hi'}],
            'tool_choice': {'type': 'function', 'function': {'name': 'get_time'}},
            'max_completion_tokens': 128,
            'stream': False,
        }
    )
    assert body['stream'] is True
    assert body['messages'][0]['role'] == 'system'
    assert body['tool_choice'] == 'get_time'
    assert body['max_tokens'] == 128
    assert 'max_completion_tokens' not in body


def test_prepare_body_keeps_explicit_stream_options() -> None:
    body = gw.prepare_chat_body(
        {'model': 'm', 'messages': [], 'stream_options': {'include_usage': False}}
    )
    assert body['stream_options'] == {'include_usage': False}


async def test_refresh_token_returns_new_secrets(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_REFRESH).mock(
            return_value=httpx.Response(
                200,
                json={
                    'code': 0,
                    'data': {
                        'accessToken': 'tok-access-2',
                        'refreshToken': 'tok-refresh-2',
                        'expiresIn': 3600,
                        'domain': 'www.codebuddy.cn',
                    },
                },
            )
        )
        updated = await client.refresh_token(variant='cn', secrets=SECRETS)

    assert updated is not None
    assert updated['access_token'] == 'tok-access-2'
    assert updated['refresh_token'] == 'tok-refresh-2'
    assert updated['uid'] == 'u-1'  # 原有字段保留
    request = route.calls[0].request
    assert request.headers['x-refresh-token'] == 'tok-refresh-1'
    assert request.headers['x-auth-refresh-source'] == 'plugin'


async def test_refresh_without_refresh_token_returns_none(client) -> None:
    assert await client.refresh_token(variant='cn', secrets={'access_token': 'x'}) is None


async def test_refresh_failure_returns_none(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_REFRESH).mock(return_value=json_error(500, {'code': 500, 'msg': 'boom'}))
        assert await client.refresh_token(variant='cn', secrets=SECRETS) is None


async def test_fetch_models_parses_enterprise_payload(client) -> None:
    payload = {
        'code': 0,
        'data': {
            'models': [
                {'id': 'glm-5.2', 'name': 'GLM 5.2', 'maxInputTokens': 1000000, 'maxOutputTokens': 131072},
                {'id': 'nes-embed', 'name': 'embed'},
            ],
            'agents': [{'name': 'cli', 'models': ['glm-5.2', 'kimi-k3']}],
        },
    }
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=httpx.Response(200, json=payload))
        models = await client.fetch_models(variant='cn', secrets=SECRETS)
    assert [item['id'] for item in models] == ['glm-5.2', 'kimi-k3']
    assert models[0]['contextWindow'] == 1000000
    assert models[0]['maxOutputTokens'] == 131072


async def test_fetch_models_falls_back_to_v3_config(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=json_error(404, {'code': 404, 'msg': 'not found'}))
        mock.get(CN_V3).mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'models': [{'id': 'kimi-k3'}]}})
        )
        models = await client.fetch_models(variant='cn', secrets=SECRETS)
    assert [item['id'] for item in models] == ['kimi-k3']


async def test_fetch_models_all_paths_fail(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=json_error(404, {'code': 404}))
        mock.get(CN_V3).mock(return_value=json_error(500, {'code': 500}))
        with pytest.raises(UpstreamFailure):
            await client.fetch_models(variant='cn', secrets=SECRETS)


async def test_ai_realm_uses_global_endpoints(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post('https://www.workbuddy.ai/v2/chat/completions').mock(
            return_value=sse_response(b'data: [DONE]\n\n')
        )
        mock.get(AI_MODELS).mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'models': [{'id': 'gpt-5.5'}]}})
        )
        stream = await client.open_chat(
            variant='ai', secrets={'access_token': 't', 'uid': 'u'}, body=BODY
        )
        await stream.aclose()
        models = await client.fetch_models(variant='ai', secrets={'access_token': 't'})
    headers = route.calls[0].request.headers
    assert headers['x-no-enterprise-id'] == '1'
    assert headers['x-domain'] == 'www.workbuddy.ai'
    assert [item['id'] for item in models] == ['gpt-5.5']


async def test_non_sse_200_is_wrapped_as_single_frame(client) -> None:
    """上游偶尔降级成整包 JSON：包成一帧 SSE，让上层聚合逻辑照常工作。"""
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(
                200,
                headers={'content-type': 'application/json'},
                json={
                    'id': 'chatcmpl-x',
                    'object': 'chat.completion',
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'hi'}}],
                },
            )
        )
        stream = await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
        chunks = [chunk async for chunk in stream.iter_bytes()]
        await stream.aclose()
    assert stream.is_synthetic
    assert chunks[0].startswith(b'data: {')
    assert chunks[-1] == b'data: [DONE]\n\n'


async def test_business_error_envelope_in_200_is_failure(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(
                200, headers={'content-type': 'application/json'}, json={'code': 12153, 'msg': 'session dead'}
            )
        )
        with pytest.raises(UpstreamFailure) as excinfo:
            await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
    assert excinfo.value.kind == gw.KIND_SESSION_DEAD


def test_error_message_is_scrubbed_and_truncated() -> None:
    message = gw._upstream_message('{"error":"Bearer sk-abcdef123456"}', 401)
    assert 'sk-abcdef123456' not in message
    assert '<redacted>' in message


async def test_timeout_is_classified(settings) -> None:
    class Boom(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):  # noqa: ANN001
            raise httpx.ConnectTimeout('boom', request=request)

    client = UpstreamClient(settings, transport=Boom())
    try:
        with pytest.raises(UpstreamFailure) as excinfo:
            await client.open_chat(variant='cn', secrets=SECRETS, body=BODY)
        assert excinfo.value.kind == gw.KIND_TIMEOUT
    finally:
        await client.aclose()


def test_parse_models_handles_plain_list() -> None:
    models = gw.parse_models({'data': {'models': [{'id': 'glm-5.2'}, {'id': 'disabled-one', 'disabled': True}]}})
    assert [item['id'] for item in models] == ['glm-5.2']
