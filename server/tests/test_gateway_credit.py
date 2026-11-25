"""单请求积分：从上游 usage/tail 帧解析真实扣费并落库；拿不到标 unknown。"""
from __future__ import annotations

import json

import pytest
import respx

from gateway_helpers import CN_CHAT, DONE, delta_frame, frame, sse_response, usage_frame


def auth_header(seeded: dict) -> dict[str, str]:
    return {'Authorization': f'Bearer {seeded["key"]}'}


@pytest.fixture
def captured(runtime, monkeypatch):
    """截获记账结果（RequestLogEntry），同时照常落库。"""
    entries = []
    original = runtime.gateway.logs.record

    def wrapper(entry):  # noqa: ANN001
        entries.append(entry)
        return original(entry)

    monkeypatch.setattr(runtime.gateway.logs, 'record', wrapper)
    return entries


def credit_frame(payload: dict) -> bytes:
    return frame({'id': 'c1', 'object': 'chat.completion.chunk', 'choices': [], **payload})


async def test_chat_credit_from_usage_is_persisted(
    client, runtime, seed_api_key, seed_account, captured
) -> None:
    seed_account(uid='u-credit-0001')
    seeded = seed_api_key()
    usage = {
        'id': 'c1',
        'object': 'chat.completion.chunk',
        'choices': [],
        'usage': {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14, 'credit': 3},
    }
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), frame(usage), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert captured[-1].credit == 3
    assert captured[-1].credit_source == 'usage'
    row = runtime.db.query_one('SELECT credit FROM request_logs ORDER BY id DESC LIMIT 1')
    assert row['credit'] == 3
    assert runtime.db.query_one('SELECT credits FROM usage_daily')['credits'] == 3
    assert runtime.db.query_one('SELECT credits FROM usage_hourly')['credits'] == 3


async def test_chat_credit_from_top_level_field(client, runtime, seed_api_key, seed_account, captured) -> None:
    """部分渠道把 credit 放在帧顶层而不是 usage 里。"""
    seed_account(uid='u-credit-0002')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), credit_frame({'credit': 2.5}), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert captured[-1].credit == 2.5
    assert runtime.db.query_one('SELECT credit FROM request_logs')['credit'] == 2.5


async def test_responses_credit_plural_field(client, runtime, seed_api_key, seed_account, captured) -> None:
    seed_account(uid='u-credit-0003')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), credit_frame({'credits': 4}), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/responses', headers=auth_header(seeded), json={'model': 'glm-5.2', 'input': 'hi', 'stream': True}
        )
    assert captured[-1].credit == 4
    assert runtime.db.query_one('SELECT credits FROM usage_daily')['credits'] == 4


async def test_messages_non_stream_credit_from_string(client, runtime, seed_api_key, seed_account, captured) -> None:
    seed_account(uid='u-credit-0004')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), credit_frame({'credits': '6'}), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/messages',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'max_tokens': 32, 'messages': [{'role': 'user', 'content': 'hi'}]},
        )
    assert captured[-1].credit == 6
    assert captured[-1].credit_source == 'usage'


async def test_missing_credit_is_unknown_not_estimated(
    client, runtime, seed_api_key, seed_account, captured
) -> None:
    seed_account(uid='u-credit-0005')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), usage_frame(9, 2), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert captured[-1].credit == 0
    assert captured[-1].credit_source == 'unknown'
    assert runtime.db.query_one('SELECT credit FROM request_logs')['credit'] == 0


@pytest.mark.parametrize('bad', [-1, True, 'abc', None, {'v': 1}])
async def test_invalid_credit_values_are_ignored(
    client, runtime, seed_api_key, seed_account, captured, bad
) -> None:
    seed_account(uid=f'u-credit-bad-{str(bad)[:6]}')
    seeded = seed_api_key()
    chunks = [
        delta_frame('ok'),
        delta_frame('', finish_reason='stop'),
        credit_frame({'credit': bad, 'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'credit': bad}}),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert captured[-1].credit == 0
    assert captured[-1].credit_source == 'unknown'


async def test_last_credit_frame_wins(client, runtime, seed_api_key, seed_account, captured) -> None:
    seed_account(uid='u-credit-0006')
    seeded = seed_api_key()
    chunks = [
        delta_frame('ok'),
        credit_frame({'credit': 1}),
        delta_frame('', finish_reason='stop'),
        credit_frame({'usage': {'prompt_tokens': 2, 'completion_tokens': 1, 'credit': 7}}),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert captured[-1].credit == 7


async def test_credit_frame_split_across_chunks(client, runtime, seed_api_key, seed_account, captured) -> None:
    """credit 帧被 TCP 切成两块时也要解析到（判据在解码后的帧上）。"""
    seed_account(uid='u-credit-0008')
    seeded = seed_api_key()
    head = b'data: {"credit": '
    tail = b'5}\n\n'
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), head, tail, DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        await client.post(
            '/v1/chat/completions',
            headers=auth_header(seeded),
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
        )
    assert captured[-1].credit == 5
    assert runtime.db.query_one('SELECT credit FROM request_logs')['credit'] == 5


async def test_credits_accumulate_across_requests(client, runtime, seed_api_key, seed_account) -> None:
    seed_account(uid='u-credit-0007')
    seeded = seed_api_key()
    chunks = [delta_frame('ok'), delta_frame('', finish_reason='stop'), credit_frame({'credit': 2}), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        for _ in range(3):
            await client.post(
                '/v1/chat/completions',
                headers=auth_header(seeded),
                json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
            )
    daily = runtime.db.query_one('SELECT requests, credits FROM usage_daily')
    assert daily['requests'] == 3
    assert daily['credits'] == 6


def test_credit_number_normalizes() -> None:
    from ofa.gateway.relay import credit_number

    assert credit_number(3) == 3.0
    assert credit_number('2.5') == 2.5
    assert credit_number(-1) is None
    assert credit_number(True) is None
    assert credit_number('') is None
    assert credit_number(float('nan')) is None
