"""扫码登录状态机：start / poll / cancel，全部用 respx 拦截上游。"""
from __future__ import annotations

import base64
import json

import httpx
import respx

from ofa.ids import iso_after, new_id, now_iso, parse_iso

CN_STATE = 'https://copilot.tencent.com/v2/plugin/auth/state'
CN_TOKEN = 'https://copilot.tencent.com/v2/plugin/auth/token'
CN_ACCOUNT = 'https://copilot.tencent.com/v2/plugin/login/account'
AI_STATE = 'https://www.workbuddy.ai/v2/plugin/auth/state'

STATE_BODY = {'code': 0, 'data': {'state': 'st-1', 'authUrl': 'https://www.codebuddy.cn/login?state=st-1'}}
TOKEN_BODY = {
    'code': 0,
    'data': {
        'accessToken': 'tok-access-1',
        'refreshToken': 'tok-refresh-1',
        'expiresIn': 3600,
        'domain': 'www.codebuddy.cn',
    },
}
PROFILE_BODY = {
    'code': 0,
    'data': {
        'uid': 'u-12345678',
        'nickname': 'Ablaze',
        'enterpriseId': 'ent-1',
        'domain': 'www.codebuddy.cn',
    },
}


def png_data_url_payload(body: dict) -> bytes:
    prefix = 'data:image/png;base64,'
    assert body['qrImageDataUrl'].startswith(prefix)
    return base64.b64decode(body['qrImageDataUrl'][len(prefix):])


def insert_flow(runtime, *, variant='cn', status='confirmed', account_id=None, error=None) -> str:
    flow_id = new_id('flow')
    stamp = now_iso()
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO login_flows (id, variant, status, state_json, account_id, error,'
            ' created_at, expires_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                flow_id,
                variant,
                status,
                json.dumps({'state': 'st-1', 'authUrl': 'https://example.test/qr'}),
                account_id,
                error,
                stamp,
                iso_after(300),
                stamp,
            ),
        )
    return flow_id


async def test_login_start_returns_qr_payload(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        response = await client.post('/api/auth/login/start', json={'variant': 'cn'})
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {'flowId', 'variant', 'qrImageDataUrl', 'expiresAt', 'pollIntervalMs'}
    assert body['flowId'].startswith('flow_')
    assert body['variant'] == 'cn'
    assert body['pollIntervalMs'] == 1500
    assert parse_iso(body['expiresAt']) > parse_iso(now_iso())
    assert png_data_url_payload(body)[:8] == b'\x89PNG\r\n\x1a\n'


async def test_login_start_reuses_active_flow(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        first = await client.post('/api/auth/login/start', json={'variant': 'cn'})
        second = await client.post('/api/auth/login/start', json={'variant': 'cn'})
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()['flowId'] == second.json()['flowId']
    assert route.call_count == 1


async def test_login_start_can_return_auth_url_for_cli(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        body = (
            await client.post('/api/auth/login/start', json={'variant': 'cn', 'includeAuthUrl': True})
        ).json()
    assert body['authUrl'].startswith('https://www.codebuddy.cn/login')


async def test_ai_variant_uses_global_endpoint(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(AI_STATE).mock(
            return_value=httpx.Response(
                200,
                json={'code': 0, 'data': {'state': 'st-ai', 'authUrl': 'https://www.workbuddy.ai/login'}},
            )
        )
        response = await client.post('/api/auth/login/start', json={'variant': 'ai'})
    assert response.status_code == 201
    assert response.json()['variant'] == 'ai'
    assert route.called


async def test_poll_pending_then_confirmed(client, runtime) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        token_route = mock.get(CN_TOKEN)
        token_route.mock(
            side_effect=[
                httpx.Response(200, json={'code': 0, 'data': {}}),
                httpx.Response(200, json=TOKEN_BODY),
            ]
        )
        mock.get(CN_ACCOUNT).mock(return_value=httpx.Response(200, json=PROFILE_BODY))

        start = await client.post('/api/auth/login/start', json={'variant': 'cn'})
        flow_id = start.json()['flowId']
        pending = await client.get(f'/api/auth/login/{flow_id}')
        confirmed = await client.get(f'/api/auth/login/{flow_id}')

    assert pending.status_code == 200
    assert pending.json()['status'] == 'pending'
    assert pending.json()['account'] is None
    assert pending.json()['error'] is None

    body = confirmed.json()
    assert body['status'] == 'confirmed'
    assert body['account']['nickname'] == 'Ablaze'
    assert body['account']['uidMasked'] == 'u***5678'
    assert body['account']['tokenExpiresAt'] is not None
    assert 'tok-access-1' not in confirmed.text
    assert 'refreshToken' not in confirmed.text

    account_id = body['account']['id']
    assert runtime.store.count() == 1
    secrets = runtime.store.get_secrets(account_id)
    assert secrets['access_token'] == 'tok-access-1'
    assert secrets['refresh_token'] == 'tok-refresh-1'
    assert secrets['domain'] == 'www.codebuddy.cn'


async def test_poll_confirmed_is_idempotent(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        mock.get(CN_TOKEN).mock(return_value=httpx.Response(200, json=TOKEN_BODY))
        mock.get(CN_ACCOUNT).mock(return_value=httpx.Response(200, json=PROFILE_BODY))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        first = await client.get(f'/api/auth/login/{flow_id}')
        second = await client.get(f'/api/auth/login/{flow_id}')
        assert mock.get(CN_TOKEN).call_count == 1
    assert first.json()['account']['id'] == second.json()['account']['id']


async def test_poll_expired_flow_does_not_call_upstream(client, runtime) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        with runtime.db.write() as conn:
            conn.execute(
                'UPDATE login_flows SET expires_at = ? WHERE id = ?', (iso_after(-5), flow_id)
            )
        response = await client.get(f'/api/auth/login/{flow_id}')
    assert response.status_code == 200
    assert response.json()['status'] == 'expired'
    assert '过期' in response.json()['error']


async def test_poll_unknown_flow(client) -> None:
    response = await client.get('/api/auth/login/flow_missing')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'flow_not_found'


async def test_cancel_flow(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        cancelled = await client.post(f'/api/auth/login/{flow_id}/cancel')
        polled = await client.get(f'/api/auth/login/{flow_id}')
    assert cancelled.status_code == 200
    assert cancelled.json()['status'] == 'cancelled'
    assert polled.json()['status'] == 'cancelled'


async def test_cancel_confirmed_flow_conflicts(client, runtime, seed_account) -> None:
    account = seed_account()
    flow_id = insert_flow(runtime, status='confirmed', account_id=account['id'])
    response = await client.post(f'/api/auth/login/{flow_id}/cancel')
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'flow_already_confirmed'


async def test_cancel_unknown_flow(client) -> None:
    response = await client.post('/api/auth/login/flow_missing/cancel')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'flow_not_found'


async def test_start_timeout_maps_to_504(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(side_effect=httpx.ConnectTimeout('boom'))
        response = await client.post('/api/auth/login/start', json={'variant': 'cn'})
    assert response.status_code == 504
    assert response.json()['error']['code'] == 'upstream_timeout'


async def test_start_upstream_error_maps_to_502(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json={'code': 10085, 'msg': 'risk'}))
        response = await client.post('/api/auth/login/start', json={'variant': 'cn'})
    assert response.status_code == 502
    assert response.json()['error']['code'] == 'upstream_error'


async def test_domain_mismatch_is_rejected(client, runtime) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        mock.get(CN_TOKEN).mock(
            return_value=httpx.Response(
                200,
                json={'code': 0, 'data': {'accessToken': 'tok-x', 'domain': 'www.workbuddy.ai'}},
            )
        )
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        response = await client.get(f'/api/auth/login/{flow_id}')
    assert response.json()['status'] == 'error'
    assert 'domain' in response.json()['error']
    assert runtime.store.count() == 0


async def test_poll_upstream_error_sets_flow_error(client) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        mock.get(CN_TOKEN).mock(side_effect=httpx.ReadTimeout('slow'))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        response = await client.get(f'/api/auth/login/{flow_id}')
    assert response.status_code == 200
    assert response.json()['status'] == 'error'
    assert '超时' in response.json()['error']


async def test_profile_missing_uid_sets_flow_error(client, runtime) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        mock.get(CN_TOKEN).mock(return_value=httpx.Response(200, json=TOKEN_BODY))
        mock.get(CN_ACCOUNT).mock(return_value=httpx.Response(200, json={'code': 0, 'data': {}}))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        response = await client.get(f'/api/auth/login/{flow_id}')
    assert response.json()['status'] == 'error'
    assert runtime.store.count() == 0


async def test_login_logs_never_leak_token_or_full_uid(client, caplog) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        mock.get(CN_TOKEN).mock(return_value=httpx.Response(200, json=TOKEN_BODY))
        mock.get(CN_ACCOUNT).mock(return_value=httpx.Response(200, json=PROFILE_BODY))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        await client.get(f'/api/auth/login/{flow_id}')

    text = caplog.text
    assert 'tok-access-1' not in text
    assert 'tok-refresh-1' not in text
    assert 'u-12345678' not in text
    assert 'u***5678' in text


async def test_login_without_dpapi_refuses_plaintext(client, runtime, monkeypatch) -> None:
    from ofa.security import dpapi

    monkeypatch.setattr(dpapi, '_SUPPORTED', False)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_STATE).mock(return_value=httpx.Response(200, json=STATE_BODY))
        mock.get(CN_TOKEN).mock(return_value=httpx.Response(200, json=TOKEN_BODY))
        mock.get(CN_ACCOUNT).mock(return_value=httpx.Response(200, json=PROFILE_BODY))
        flow_id = (await client.post('/api/auth/login/start', json={'variant': 'cn'})).json()['flowId']
        response = await client.get(f'/api/auth/login/{flow_id}')
    body = response.json()
    assert body['status'] == 'error'
    assert 'not_supported' in body['error']
    assert runtime.store.count() == 0
    assert runtime.db.scalar('SELECT COUNT(*) FROM account_secrets') == 0
