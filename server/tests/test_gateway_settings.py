"""`/api/gateway/settings`：默认值、部分更新、校验边界、不影响 backend 设置键。"""
from __future__ import annotations

import json

from ofa.gateway.settings_store import KEY_ALIASES, KEY_RETENTION


async def test_get_returns_defaults(client) -> None:
    response = await client.get('/api/gateway/settings')
    assert response.status_code == 200
    body = response.json()
    assert body['modelAliases'] == {}
    assert body['logRetentionDays'] == 90
    assert body['limits']['maxAliases'] == 100
    assert body['limits']['logRetentionDays'] == {'min': 1, 'max': 365}


async def test_put_updates_both_keys_and_persists(client, runtime) -> None:
    response = await client.put(
        '/api/gateway/settings',
        json={'modelAliases': {'fast': 'glm-5.2'}, 'logRetentionDays': 30},
    )
    assert response.status_code == 200
    body = response.json()
    assert body['modelAliases'] == {'fast': 'glm-5.2'}
    assert body['logRetentionDays'] == 30

    rows = runtime.db.query('SELECT key, value_json FROM settings ORDER BY key')
    stored = {row['key']: json.loads(row['value_json']) for row in rows}
    assert stored[KEY_ALIASES] == {'fast': 'glm-5.2'}
    assert stored[KEY_RETENTION] == 30

    again = await client.get('/api/gateway/settings')
    assert again.json()['logRetentionDays'] == 30


async def test_put_partial_keeps_other_field(client) -> None:
    await client.put('/api/gateway/settings', json={'modelAliases': {'a': 'm1'}, 'logRetentionDays': 7})
    response = await client.put('/api/gateway/settings', json={'logRetentionDays': 14})
    body = response.json()
    assert body['modelAliases'] == {'a': 'm1'}
    assert body['logRetentionDays'] == 14


async def test_put_rejects_too_many_aliases(client) -> None:
    aliases = {f'alias-{index}': f'model-{index}' for index in range(101)}
    response = await client.put('/api/gateway/settings', json={'modelAliases': aliases})
    assert response.status_code == 422
    body = response.json()
    assert body['error']['code'] == 'invalid_request'
    assert body['error']['details']['field'] == 'modelAliases'


async def test_put_rejects_bad_retention(client) -> None:
    for value in (0, 366, '90', True, 1.5):
        response = await client.put('/api/gateway/settings', json={'logRetentionDays': value})
        assert response.status_code == 422, value
        assert response.json()['error']['details']['field'] == 'logRetentionDays'


async def test_put_rejects_unknown_key(client) -> None:
    response = await client.put('/api/gateway/settings', json={'somethingElse': 1})
    assert response.status_code == 422
    assert response.json()['error']['details']['field'] == 'somethingElse'


async def test_put_rejects_empty_alias(client) -> None:
    response = await client.put('/api/gateway/settings', json={'modelAliases': {'  ': 'x'}})
    assert response.status_code == 422


async def test_put_does_not_touch_backend_settings(client, runtime) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)',
            ('scheduler.checkin', json.dumps({'enabled': True, 'times': ['09:00']}), '2026-01-01T00:00:00+08:00'),
        )
    await client.put('/api/gateway/settings', json={'logRetentionDays': 5})
    row = runtime.db.query_one("SELECT value_json FROM settings WHERE key = 'scheduler.checkin'")
    assert json.loads(row['value_json']) == {'enabled': True, 'times': ['09:00']}


async def test_put_writes_audit_without_alias_names(client, runtime) -> None:
    await client.put('/api/gateway/settings', json={'modelAliases': {'secretive': 'glm-5.2'}})
    row = runtime.db.query_one(
        "SELECT action, detail_json FROM audit_logs WHERE action = 'gateway.settings.update'"
    )
    assert row is not None
    detail = json.loads(row['detail_json'])
    assert detail['aliasCount'] == 1
    assert 'secretive' not in row['detail_json']
