"""Token 续期：阈值、协议头、原子落库、失败只标 need_relogin。"""
from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
import respx

from ofa.ids import iso_after, parse_iso
from ofa.tencent.refresh import needs_refresh

REFRESH_CN = 'https://copilot.tencent.com/v2/plugin/auth/token/refresh'
REFRESH_AI = 'https://www.workbuddy.ai/v2/plugin/auth/token/refresh'
NEW_TOKEN = {
    'code': 0,
    'data': {
        'accessToken': 'tok-new-abcdef123456',
        'refreshToken': 'rt-new-abcdef123456',
        'expiresIn': 7200,
        'domain': 'www.codebuddy.cn',
    },
}


@pytest.mark.parametrize(
    ('offset_days', 'expected'),
    [(2, True), (3, True), (5, False), (60, False), (-1, True)],
)
def test_needs_refresh_threshold(offset_days: int, expected: bool) -> None:
    now = datetime.now().astimezone()
    expires = (now + timedelta(days=offset_days)).isoformat(timespec='seconds')
    assert needs_refresh(expires, now=now) is expected


def test_needs_refresh_unknown_expiry_is_due() -> None:
    assert needs_refresh(None) is True
    assert needs_refresh('not-a-date') is True


async def test_refresh_success_updates_secrets_and_expiry(runtime, seed_account) -> None:
    account = seed_account(access_token='tok-old-abcdef123456', refresh_token='rt-old-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(86400))  # 剩 1 天

    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(REFRESH_CN).mock(return_value=httpx.Response(200, json=NEW_TOKEN))
        result = await runtime.refresher.ensure_fresh(account['id'])

    assert result['ok'] is True
    assert result['refreshed'] is True

    secrets = runtime.store.get_secrets(account['id'])
    assert secrets['access_token'] == 'tok-new-abcdef123456'
    assert secrets['refresh_token'] == 'rt-new-abcdef123456'

    row = runtime.store.get_row(account['id'])
    assert row['status'] == 'active'
    remaining = parse_iso(row['token_expires_at']) - datetime.now().astimezone()
    assert remaining > timedelta(hours=1)

    logs = runtime.store.list_checkin_logs(account['id'], 5)
    assert (logs[0]['kind'], logs[0]['status']) == ('keepalive', 'ok')

    request = route.calls.last.request
    assert request.headers['X-Refresh-Token'] == 'rt-old-abcdef123456'
    assert request.headers['X-Auth-Refresh-Source'] == 'plugin'
    assert request.headers['Authorization'] == 'Bearer tok-old-abcdef123456'


async def test_refresh_writes_both_tables_in_one_transaction(runtime, seed_account) -> None:
    account = seed_account(refresh_token='rt-old-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(3600))
    with respx.mock(assert_all_called=False) as mock:
        mock.post(REFRESH_CN).mock(return_value=httpx.Response(200, json=NEW_TOKEN))
        await runtime.refresher.ensure_fresh(account['id'])

    secret_row = runtime.db.query_one(
        'SELECT updated_at FROM account_secrets WHERE account_id = ?', (account['id'],)
    )
    account_row = runtime.store.get_row(account['id'])
    assert secret_row['updated_at'] == account_row['updated_at']


async def test_refresh_skips_when_not_due(runtime, seed_account) -> None:
    account = seed_account(refresh_token='rt-old-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(10 * 86400))
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(REFRESH_CN).mock(return_value=httpx.Response(200, json=NEW_TOKEN))
        result = await runtime.refresher.ensure_fresh(account['id'])
    assert result['reason'] == 'not_due'
    assert result['refreshed'] is False
    assert route.call_count == 0


async def test_force_refresh_ignores_threshold(runtime, seed_account) -> None:
    account = seed_account(refresh_token='rt-old-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(30 * 86400))
    with respx.mock(assert_all_called=False) as mock:
        mock.post(REFRESH_CN).mock(return_value=httpx.Response(200, json=NEW_TOKEN))
        result = await runtime.refresher.ensure_fresh(account['id'], force=True)
    assert result['refreshed'] is True


async def test_refresh_failure_marks_need_relogin_and_keeps_account(runtime, seed_account) -> None:
    account = seed_account(access_token='tok-old-abcdef123456', refresh_token='rt-old-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(3600))

    with respx.mock(assert_all_called=False) as mock:
        mock.post(REFRESH_CN).mock(
            return_value=httpx.Response(401, json={'code': 12153, 'msg': 'invalid_grant'})
        )
        result = await runtime.refresher.ensure_fresh(account['id'])

    assert result['ok'] is False
    assert result['reason'] == 'refresh_failed'
    row = runtime.store.get_row(account['id'])
    assert row['status'] == 'need_relogin'
    # 账号与凭据都必须原样保留（一次抖动不能丢号）
    assert runtime.store.count() == 1
    secrets = runtime.store.get_secrets(account['id'])
    assert secrets['access_token'] == 'tok-old-abcdef123456'
    assert secrets['refresh_token'] == 'rt-old-abcdef123456'
    logs = runtime.store.list_checkin_logs(account['id'], 5)
    assert (logs[0]['kind'], logs[0]['status']) == ('keepalive', 'failed')


async def test_refresh_missing_refresh_token_does_not_call_upstream(runtime, seed_account) -> None:
    account = seed_account(refresh_token='')
    runtime.store.update_token_expiry(account['id'], iso_after(3600))
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(REFRESH_CN).mock(return_value=httpx.Response(200, json=NEW_TOKEN))
        result = await runtime.refresher.ensure_fresh(account['id'])
    assert result['reason'] == 'missing_refresh_token'
    assert route.call_count == 0
    assert runtime.store.get_row(account['id'])['status'] == 'need_relogin'
    assert runtime.store.get_secrets(account['id']) is not None


async def test_refresh_uses_variant_endpoint(runtime, seed_account) -> None:
    account = seed_account(variant='ai', refresh_token='rt-ai-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(3600))
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(REFRESH_AI).mock(
            return_value=httpx.Response(
                200, json={'code': 0, 'data': {'accessToken': 'tok-ai-new', 'expiresIn': 3600}}
            )
        )
        result = await runtime.refresher.ensure_fresh(account['id'])
    assert result['refreshed'] is True
    assert route.called
    assert runtime.store.get_secrets(account['id'])['access_token'] == 'tok-ai-new'


async def test_refresh_timeout_is_structured_failure(runtime, seed_account) -> None:
    account = seed_account(refresh_token='rt-old-abcdef123456')
    runtime.store.update_token_expiry(account['id'], iso_after(600))
    with respx.mock(assert_all_called=False) as mock:
        mock.post(REFRESH_CN).mock(side_effect=httpx.ConnectTimeout('boom'))
        result = await runtime.refresher.ensure_fresh(account['id'])
    assert result['ok'] is False
    assert '超时' in result['message']
    assert runtime.store.get_row(account['id'])['status'] == 'need_relogin'
