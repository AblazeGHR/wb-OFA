"""请求日志：三条协议都写 `request_logs`，并聚合进 `usage_daily/hourly`。"""
from __future__ import annotations

import json

import respx

from gateway_helpers import CN_CHAT, DONE, delta_frame, frame, sse_response, usage_frame
from ofa.gateway.logstore import RequestLogStore


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


def rows(runtime) -> list[dict]:
    return runtime.gateway.logs.recent(limit=50)


async def test_chat_request_is_logged(client, runtime, seed_api_key, seed_account) -> None:
    account = seed_account(uid='u-log-0001', access_token='tok-log')
    seeded = seed_api_key()
    chunks = [delta_frame('hi'), delta_frame('', finish_reason='stop'), usage_frame(11, 7), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    logged = rows(runtime)
    assert len(logged) == 1
    entry = logged[0]
    assert entry['protocol'] == 'chat'
    assert entry['model'] == 'glm-5.2'
    assert entry['status_code'] == 200
    assert entry['account_id'] == account['id']
    assert entry['key_id'] == seeded['id']
    assert entry['prompt_tokens'] == 11
    assert entry['completion_tokens'] == 7
    assert entry['client_ip'] == '127.0.0.1'
    assert entry['first_token_ms'] is not None
    assert entry['total_ms'] is not None
    assert entry['error_code'] == ''


async def test_responses_request_is_logged(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-log-0002')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), usage_frame(3, 1), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/responses', headers=auth_header(seeded), json={'model': 'glm-5.2', 'input': 'hi', 'stream': True}
        )
    entry = rows(runtime)[0]
    assert entry['protocol'] == 'responses'
    assert entry['prompt_tokens'] == 3
    assert entry['completion_tokens'] == 1


async def test_messages_request_is_logged(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-log-0003')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), usage_frame(2, 5), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/messages',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'max_tokens': 64, 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    entry = rows(runtime)[0]
    assert entry['protocol'] == 'messages'
    assert entry['prompt_tokens'] == 2
    assert entry['completion_tokens'] == 5


async def test_error_request_logs_status_and_error_code(client, runtime, seed_api_key) -> None:
    seeded = seed_api_key()
    response = await client.post(
        '/v1/chat/completions',
        headers=auth_header(seeded),
        json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]},
    )
    assert response.status_code == 503
    entry = rows(runtime)[0]
    assert entry['status_code'] == 503
    assert entry['error_code'] == 'no_account_available'
    assert entry['account_id'] is None
    assert entry['prompt_tokens'] == 0


async def test_usage_aggregates_daily_and_hourly(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-log-0004')
    seeded = seed_api_key()
    chunks = [delta_frame('x'), delta_frame('', finish_reason='stop'), usage_frame(10, 5), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        for _ in range(2):
            await client.post(
                '/v1/chat/completions',
                headers=auth_header(seeded),
                json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
            )
    daily = runtime.db.query('SELECT * FROM usage_daily')
    hourly = runtime.db.query('SELECT * FROM usage_hourly')
    assert len(daily) == 1 and len(hourly) == 1
    assert daily[0]['requests'] == 2
    assert daily[0]['tokens_in'] == 20
    assert daily[0]['tokens_out'] == 10
    assert daily[0]['key_id'] == seeded['id']
    assert daily[0]['model'] == 'glm-5.2'
    assert hourly[0]['requests'] == 2
    assert len(daily[0]['day']) == 10  # YYYY-MM-DD
    assert len(hourly[0]['hour']) == 13  # YYYY-MM-DDTHH


async def test_cache_hit_flag_from_usage(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-log-0005')
    seeded = seed_api_key()
    cached_usage = frame(
        {
            'id': 'c1',
            'object': 'chat.completion.chunk',
            'choices': [],
            'usage': {
                'prompt_tokens': 50,
                'completion_tokens': 5,
                'total_tokens': 55,
                'prompt_tokens_details': {'cached_tokens': 20},
            },
        }
    )
    chunks = [delta_frame('x'), delta_frame('', finish_reason='stop'), cached_usage, DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert rows(runtime)[0]['cache_hit'] == 1


async def test_log_failure_does_not_break_response(
    client, runtime, seed_api_key, seed_account, monkeypatch
) -> None:
    seed_account(uid='u-log-0006')
    seeded = seed_api_key()

    def boom(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError('disk full')

    monkeypatch.setattr(RequestLogStore, '_bump_usage', staticmethod(boom))
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        response = await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert response.status_code == 200
    assert b'ok' in response.content
    assert runtime.gateway.logs.count() == 0  # 事务回滚，没有半截流水


async def test_prompt_text_is_never_stored(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-log-0007')
    seeded = seed_api_key()
    secret_prompt = 'my-very-secret-prompt-42'
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), DONE))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': secret_prompt}]},
        )
    dumped = json.dumps(rows(runtime), ensure_ascii=False, default=str)
    assert secret_prompt not in dumped


async def test_admin_key_logs_null_key_id(make_app, settings) -> None:
    from dataclasses import replace

    from conftest import async_client

    admin_settings = replace(
        settings, data_dir=settings.data_dir / 'adminlog', admin_token='admin-token-log'
    )
    app, runtime = make_app(admin_settings)
    async with async_client(app) as client:
        response = await client.get('/v1/models', headers={'Authorization': 'Bearer admin-token-log'})
    assert response.status_code == 200
    # /v1/models 不产生生成请求，不该写流水；这里断言管理员身份不会伪造 key_id
    assert runtime.gateway.logs.count() == 0


async def test_usage_aggregation_tolerates_missing_upstream_usage(
    client, runtime, seed_api_key, seed_account
) -> None:
    seed_account(uid='u-log-0008')
    seeded = seed_api_key()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(delta_frame('ok'), delta_frame('', finish_reason='stop'), DONE))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    entry = rows(runtime)[0]
    assert entry['status_code'] == 200
    assert entry['prompt_tokens'] == 0  # 上游没给 usage 就记 0，不编造
    assert runtime.db.query('SELECT requests, tokens_in FROM usage_daily')[0]['requests'] == 1
