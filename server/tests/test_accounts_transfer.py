"""账号导入/导出：默认元数据、secrets 确认门、dry-run、overwrite、上限与脱敏。"""
from __future__ import annotations

import httpx

from ofa.ids import iso_after


def import_item(uid: str, *, variant: str = 'cn', nickname: str = '', with_secrets: bool = True) -> dict:
    item = {
        'variant': variant,
        'uid': uid,
        'nickname': nickname,
        'tokenExpiresAt': iso_after(30 * 86400),
    }
    if with_secrets:
        item['secrets'] = {
            'access_token': f'tok-{uid}-abcdef123456',
            'refresh_token': f'rt-{uid}-abcdef123456',
            'uid': uid,
            'domain': '',
            'enterprise_id': '',
            'raw': {'profile': {'uid': uid}},
        }
    return item


async def test_export_default_is_metadata_only(client, seed_account) -> None:
    account = seed_account(uid='u-11111111', nickname='甲')
    response = await client.get('/api/accounts/export')
    assert response.status_code == 200
    body = response.json()
    assert body['version'] == 1
    assert body['exportedAt']
    assert len(body['accounts']) == 1
    item = body['accounts'][0]
    assert item == {
        'variant': 'cn',
        'uid': 'u-11111111',
        'nickname': '甲',
        'tokenExpiresAt': None,
    }
    assert 'tok-seed' not in response.text
    assert account['id'] not in response.text  # 不导出内部 id


async def test_export_secrets_requires_confirm(client, seed_account) -> None:
    seed_account(uid='u-11111111')
    response = await client.get('/api/accounts/export?includeSecrets=true')
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'confirm_required'
    assert 'tok-seed' not in response.text


async def test_export_secrets_with_confirm(client, seed_account) -> None:
    seed_account(uid='u-11111111', access_token='tok-export-abcdef123456')
    response = await client.get('/api/accounts/export?includeSecrets=true&confirm=true')
    assert response.status_code == 200
    secrets = response.json()['accounts'][0]['secrets']
    assert secrets['access_token'] == 'tok-export-abcdef123456'
    assert secrets['uid'] == 'u-11111111'
    # 白名单之外的字段不会被带出
    assert set(secrets) <= {
        'access_token',
        'refresh_token',
        'expires_at',
        'domain',
        'enterprise_id',
        'uid',
        'raw',
    }


async def test_import_dry_run_classifies_without_writing(client, runtime, seed_account) -> None:
    seed_account(uid='u-11111111', nickname='旧名')
    before = runtime.store.count()
    payload = {
        'accounts': [
            import_item('u-11111111', nickname='新名'),
            import_item('u-22222222', nickname='乙'),
        ]
    }
    response = await client.post('/api/accounts/import', json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body['dryRun'] is True
    assert body['summary'] == {'create': 1, 'update': 0, 'skip': 1, 'invalid': 0}
    assert [item['status'] for item in body['results']] == ['skip', 'create']
    assert runtime.store.count() == before
    assert 'tok-u-11111111' not in response.text


async def test_import_apply_creates_and_skips(client, runtime, seed_account) -> None:
    existing = seed_account(uid='u-11111111', nickname='旧名')
    payload = {
        'accounts': [
            import_item('u-11111111', nickname='新名'),
            import_item('u-22222222', nickname='乙'),
        ],
        'dryRun': False,
    }
    response = await client.post('/api/accounts/import', json=payload)
    body = response.json()
    assert body['summary'] == {'create': 1, 'update': 0, 'skip': 1, 'invalid': 0}
    assert runtime.store.count() == 2
    assert runtime.store.get_public(existing['id'])['nickname'] == '旧名'
    created = runtime.store.find_id_by_uid('cn', 'u-22222222')
    assert created is not None
    assert runtime.store.get_public(created)['nickname'] == '乙'


async def test_import_apply_with_overwrite_updates(client, runtime, seed_account) -> None:
    account = seed_account(uid='u-11111111', nickname='旧名', access_token='tok-old-123456')
    payload = {
        'accounts': [import_item('u-11111111', nickname='新名')],
        'dryRun': False,
        'overwrite': True,
    }
    response = await client.post('/api/accounts/import', json=payload)
    assert response.json()['summary'] == {'create': 0, 'update': 1, 'skip': 0, 'invalid': 0}
    updated = runtime.store.get_public(account['id'])
    assert updated['nickname'] == '新名'
    secrets = runtime.store.get_secrets(account['id'])
    assert secrets['access_token'] == 'tok-u-11111111-abcdef123456'


async def test_import_invalid_entries_are_reported(client, runtime) -> None:
    payload = {
        'accounts': [
            {'variant': 'xx', 'uid': 'u-1', 'secrets': {'access_token': 'x'}},
            {'variant': 'cn', 'nickname': '无 uid', 'secrets': {'access_token': 'x'}},
            {'variant': 'cn', 'uid': 'u-3'},
            {'variant': 'cn', 'uid': 'u-4', 'secrets': {'refresh_token': 'r'}},
            'not-a-dict',
        ],
        'dryRun': False,
    }
    response = await client.post('/api/accounts/import', json=payload)
    body = response.json()
    assert body['summary']['invalid'] == 5
    reasons = [item['reason'] for item in body['results']]
    assert any('variant' in reason for reason in reasons)
    assert any('uid' in reason for reason in reasons)
    assert any('secrets' in reason for reason in reasons)
    assert any('accessToken' in reason for reason in reasons)
    assert runtime.store.count() == 0


async def test_import_rejects_more_than_500(client) -> None:
    payload = {'accounts': [import_item(f'u-{index:05d}') for index in range(501)]}
    response = await client.post('/api/accounts/import', json=payload)
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


async def test_export_import_roundtrip(client, runtime, seed_account) -> None:
    seed_account(uid='u-11111111', nickname='甲', access_token='tok-roundtrip-123456')
    exported = (
        await client.get('/api/accounts/export?includeSecrets=true&confirm=true')
    ).json()
    runtime.store.delete(runtime.store.find_id_by_uid('cn', 'u-11111111'))
    response = await client.post(
        '/api/accounts/import', json={'accounts': exported['accounts'], 'dryRun': False}
    )
    assert response.json()['summary'] == {'create': 1, 'update': 0, 'skip': 0, 'invalid': 0}
    account_id = runtime.store.find_id_by_uid('cn', 'u-11111111')
    assert runtime.store.get_secrets(account_id)['access_token'] == 'tok-roundtrip-123456'
