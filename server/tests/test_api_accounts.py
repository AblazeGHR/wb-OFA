"""账号 REST：快照性能、错误体、删除、鉴权边界。"""
from __future__ import annotations

import dataclasses
import time

import respx

from tests.conftest import async_client


async def test_health(client) -> None:
    response = await client.get('/api/health')
    assert response.status_code == 200
    body = response.json()
    assert body['ok'] is True
    assert body['version'] == '0.1.0'
    assert isinstance(body['uptimeSec'], int)
    assert body['sidecar'] == 'down'


async def test_accounts_list_empty(client) -> None:
    response = await client.get('/api/accounts')
    assert response.status_code == 200
    body = response.json()
    assert body['accounts'] == []
    assert body['snapshotAt']


async def test_account_detail(client, seed_account) -> None:
    account = seed_account()
    response = await client.get(f"/api/accounts/{account['id']}")
    assert response.status_code == 200
    body = response.json()
    assert body['id'] == account['id']
    assert body['variant'] == 'cn'
    assert body['uidMasked'] == 'u***5678'
    assert body['credits'] is None
    assert 'accessToken' not in response.text


async def test_account_detail_not_found(client) -> None:
    response = await client.get('/api/accounts/acc_missing')
    assert response.status_code == 404
    body = response.json()
    assert body['error']['code'] == 'account_not_found'
    assert body['error']['details'] == {}
    assert set(body['error']) == {'code', 'message', 'details'}


async def test_delete_account(client, runtime, seed_account) -> None:
    account = seed_account()
    response = await client.delete(f"/api/accounts/{account['id']}")
    assert response.status_code == 200
    assert response.json() == {'deleted': True, 'id': account['id']}
    assert runtime.store.count() == 0
    assert runtime.db.scalar('SELECT COUNT(*) FROM account_secrets') == 0
    assert runtime.db.scalar("SELECT COUNT(*) FROM audit_logs WHERE action = 'account.delete'") == 1


async def test_delete_account_not_found(client) -> None:
    response = await client.delete('/api/accounts/acc_missing')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'account_not_found'


async def test_accounts_list_is_db_snapshot_only(client, seed_account) -> None:
    for index in range(3):
        seed_account(uid=f'u-1000000{index}', nickname=f'user{index}')
    await client.get('/api/accounts')  # 预热（首次请求要建立 ASGI 通道）
    with respx.mock(assert_all_called=False) as mock:
        mock.route().mock(side_effect=AssertionError('账号列表不得触发任何外部请求'))
        started = time.perf_counter()
        response = await client.get('/api/accounts')
        elapsed = time.perf_counter() - started
    assert response.status_code == 200
    assert len(response.json()['accounts']) == 3
    assert elapsed < 0.1, f'账号列表耗时 {elapsed * 1000:.1f}ms，超出 100ms 预算'


async def test_admin_token_requires_bearer(make_app, settings) -> None:
    secured = dataclasses.replace(settings, admin_token='test-admin-token')
    app, _ = make_app(secured)
    async with async_client(app) as client:
        assert (await client.get('/api/accounts')).status_code == 401
        bad = await client.get('/api/accounts', headers={'Authorization': 'Bearer wrong-token'})
        assert bad.status_code == 401
        assert bad.json()['error']['code'] == 'unauthorized'
        ok = await client.get(
            '/api/accounts', headers={'Authorization': 'Bearer test-admin-token'}
        )
        assert ok.status_code == 200


async def test_non_loopback_client_rejected_without_token(app) -> None:
    async with async_client(app, host='10.1.2.3') as client:
        response = await client.get('/api/accounts')
    assert response.status_code == 401
    assert response.json()['error']['code'] == 'unauthorized'


async def test_validation_error_body(client) -> None:
    response = await client.post('/api/auth/login/start', json={'variant': 'xx'})
    assert response.status_code == 422
    body = response.json()
    assert body['error']['code'] == 'invalid_request'
    assert body['error']['details']['errors']


async def test_unknown_path_uses_unified_error_body(client) -> None:
    response = await client.get('/api/does-not-exist')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'not_found'


async def test_no_static_mount_when_dist_missing(client) -> None:
    response = await client.get('/')
    assert response.status_code == 404


async def test_accounts_response_is_contract_shaped(client, seed_account) -> None:
    seed_account()
    body = (await client.get('/api/accounts')).json()
    account = body['accounts'][0]
    assert set(account) == {
        'id',
        'variant',
        'nickname',
        'uidMasked',
        'status',
        'tokenExpiresAt',
        'credits',
        'lastCheckinAt',
        'checkedInToday',
        'createdAt',
        'updatedAt',
    }


async def test_static_mount_when_dist_exists(make_app, settings) -> None:
    dist = settings.repo_root / 'web' / 'dist'
    dist.mkdir(parents=True)
    (dist / 'index.html').write_text('<html><body>ofa-web</body></html>', encoding='utf-8')
    app, _ = make_app(settings)
    async with async_client(app) as client:
        response = await client.get('/')
    assert response.status_code == 200
    assert 'ofa-web' in response.text


async def test_rename_account_trims_and_audits(client, runtime, seed_account) -> None:
    account = seed_account()
    response = await client.patch(
        f"/api/accounts/{account['id']}", json={'nickname': '  新昵称  '}
    )
    assert response.status_code == 200
    body = response.json()
    assert body['nickname'] == '新昵称'
    assert body['id'] == account['id']
    row = runtime.db.query_one(
        "SELECT detail_json FROM audit_logs WHERE action = 'account.rename' AND target = ?",
        (account['id'],),
    )
    assert row is not None and '新昵称' in (row['detail_json'] or '')


async def test_rename_account_validation(client, seed_account) -> None:
    account = seed_account()
    for nickname in ('', '   ', 'x' * 41):
        response = await client.patch(
            f"/api/accounts/{account['id']}", json={'nickname': nickname}
        )
        assert response.status_code == 422
        assert response.json()['error']['code'] == 'invalid_request'

    ok = await client.patch(f"/api/accounts/{account['id']}", json={'nickname': 'x' * 40})
    assert ok.status_code == 200
    assert len(ok.json()['nickname']) == 40


async def test_rename_missing_account_returns_404(client) -> None:
    response = await client.patch('/api/accounts/acc_missing', json={'nickname': 'x'})
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'account_not_found'
