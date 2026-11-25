"""会话关联 CRUD / 幂等 / 级联 / 同步（sidecar 全 mock）。"""
from __future__ import annotations

import httpx
import pytest
import respx

from tests.test_api_sessions import clear_uid
from tests.test_api_switch import SIDECAR, sidecar_up

SYNC_URL = f'{SIDECAR}/sessions/sync'


def link_body(
    source: str,
    target: str,
    *,
    client_name: str = 'workbuddy',
    session: str = 's1',
    copy_session: str = 's1-copy',
    title: str | None = None,
) -> dict:
    payload = {
        'client': client_name,
        'sourceAccountId': source,
        'sourceSessionId': session,
        'copies': [{'accountId': target, 'sessionId': copy_session}],
    }
    if title is not None:
        payload['title'] = title
    return payload


def sync_payload(
    *,
    status: str = 'appended',
    new_hash: str | None = 'hash-new',
    conflict: dict | None = None,
    overwritten: bool = False,
) -> dict:
    payload = {
        'status': status,
        'appended': 2 if status == 'appended' else 0,
        'overwritten': overwritten,
        'newUpdatedAt': '2026-11-26T12:00:00+08:00',
        'newBaselineHash': new_hash,
        'targetAhead': False,
        'baselineStale': False,
        'baselineMissing': True,
        'sourceMessageCount': 3,
        'targetMessageCount': 1,
    }
    if conflict is not None:
        payload['conflict'] = conflict
    return payload


async def create_link(client, source: str, target: str, **overrides) -> dict:
    response = await client.post('/api/session-links', json=link_body(source, target, **overrides))
    assert response.status_code == 200, response.text
    return response.json()


# ── CRUD ────────────────────────────────────────────────
async def test_create_link_with_default_title(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    assert link['id'].startswith('link_')
    assert link['client'] == 'workbuddy'
    assert link['sourceAccountId'] == source['id']
    assert link['sourceSessionId'] == 's1'
    assert link['title'] == '会话 s1'
    assert len(link['copies']) == 1
    copy = link['copies'][0]
    assert copy['accountId'] == target['id']
    assert copy['sessionId'] == 's1-copy'
    assert copy['status'] == 'pending'
    assert copy['baselineHash'] is None
    assert copy['updatedAt']


async def test_create_link_is_idempotent_per_source(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    first = await create_link(client, source['id'], target['id'])
    second = await create_link(client, source['id'], target['id'], title='自定义标题')
    assert second['id'] == first['id']
    assert second['title'] == '自定义标题'
    assert len(second['copies']) == 1
    assert second['createdAt'] == first['createdAt']


async def test_create_link_merges_new_copies(client, seed_account, runtime) -> None:
    source = seed_account(uid='u-11111111')
    first = seed_account(uid='u-22222222')
    second = seed_account(uid='u-33333333')
    link = await create_link(client, source['id'], first['id'])
    payload = link_body(source['id'], second['id'], copy_session='s1-copy-b')
    payload['copies'].insert(
        0, {'accountId': first['id'], 'sessionId': 's1-copy'}
    )
    response = await client.post('/api/session-links', json=payload)
    assert response.status_code == 200
    assert len(response.json()['copies']) == 2
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_link_copies') == 2


async def test_list_links_filters_by_client(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    await create_link(client, source['id'], target['id'])
    await create_link(
        client, source['id'], target['id'], client_name='ide', session='ide-s1', copy_session='ide-copy'
    )
    all_links = (await client.get('/api/session-links')).json()['links']
    assert len(all_links) == 2
    ide_links = (await client.get('/api/session-links?client=ide')).json()['links']
    assert [item['client'] for item in ide_links] == ['ide']


async def test_delete_link_cascades_copies(client, seed_account, runtime) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_link_copies') == 1

    response = await client.delete(f"/api/session-links/{link['id']}")
    assert response.status_code == 200
    assert response.json() == {'deleted': True, 'id': link['id']}
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_link_copies') == 0
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_links') == 0
    # 账号与会话数据不受影响
    assert runtime.store.count() == 2

    again = await client.delete(f"/api/session-links/{link['id']}")
    assert again.status_code == 404
    assert again.json()['error']['code'] == 'link_not_found'


@pytest.mark.parametrize(
    'payload',
    [
        {'client': 'workbuddy', 'sourceAccountId': 'a', 'sourceSessionId': 's1', 'copies': []},
        {'client': 'workbuddy', 'sourceAccountId': '', 'sourceSessionId': 's1', 'copies': [{'accountId': 'b', 'sessionId': 'c'}]},
        {'client': 'workbuddy', 'sourceAccountId': 'a', 'sourceSessionId': 's1', 'copies': [{'accountId': 'b'}]},
        {'sourceAccountId': 'a', 'sourceSessionId': 's1', 'copies': [{'accountId': 'b', 'sessionId': 'c'}]},
        {'client': 'sublime', 'sourceAccountId': 'a', 'sourceSessionId': 's1', 'copies': [{'accountId': 'b', 'sessionId': 'c'}]},
    ],
)
async def test_create_link_invalid_422(client, payload) -> None:
    response = await client.post('/api/session-links', json=payload)
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


# ── 同步 ────────────────────────────────────────────────
async def test_sync_updates_baseline_and_status(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    with runtime.db.write() as conn:  # 把 updated_at 拉旧，验证同步会刷新它
        conn.execute(
            "UPDATE session_links SET updated_at = '2020-01-01T00:00:00+08:00' WHERE id = ?",
            (link['id'],),
        )

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(SYNC_URL).mock(return_value=httpx.Response(200, json=sync_payload()))
        response = await client.post(f"/api/session-links/{link['id']}/sync", json={})

    assert response.status_code == 200
    body = response.json()
    assert body['ok'] is True
    assert body['failed'] == 0
    item = body['results'][0]
    assert item['status'] == 'appended'
    assert item['appended'] == 2
    assert item['newBaselineHash'] == 'hash-new'

    stored = runtime.session_links.get(link['id'])
    assert stored['copies'][0]['baselineHash'] == 'hash-new'
    assert stored['copies'][0]['status'] == 'appended'
    assert stored['copies'][0]['updatedAt'] == '2026-11-26T12:00:00+08:00'
    assert stored['updatedAt'] != '2020-01-01T00:00:00+08:00'

    sent = route.calls.last.request.content
    import json as json_module

    payload = json_module.loads(sent)
    assert payload['client'] == 'workbuddy'
    assert payload['link']['sourceSessionId'] == 's1'
    assert payload['targetAccountId'] == target['id']
    assert payload['options'] == {'overwrite': False}
    assert payload['sourceAccount'] == {'accountId': source['id'], 'uid': 'u-11111111', 'variant': 'cn'}
    assert payload['targetAccount'] == {'accountId': target['id'], 'uid': 'u-22222222', 'variant': 'cn'}
    assert 'accessToken' not in route.calls.last.request.content.decode()


async def test_sync_conflict_keeps_old_baseline(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(SYNC_URL).mock(
            return_value=httpx.Response(
                200,
                json=sync_payload(
                    status='conflict', new_hash=None, conflict={'index': 2, 'sourceCount': 5, 'targetCount': 3}
                ),
            )
        )
        body = (
            await client.post(f"/api/session-links/{link['id']}/sync", json={})
        ).json()

    assert body['ok'] is True
    assert body['results'][0]['status'] == 'conflict'
    assert body['results'][0]['conflict']['index'] == 2
    stored = runtime.session_links.get(link['id'])
    assert stored['copies'][0]['status'] == 'conflict'
    assert stored['copies'][0]['baselineHash'] is None


async def test_sync_overwrite_passes_option(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(SYNC_URL).mock(
            return_value=httpx.Response(
                200, json=sync_payload(status='overwritten', new_hash='hash-ow', overwritten=True)
            )
        )
        body = (
            await client.post(
                f"/api/session-links/{link['id']}/sync", json={'overwrite': True}
            )
        ).json()
    assert body['results'][0]['status'] == 'overwritten'
    assert body['results'][0]['overwritten'] is True
    import json as json_module

    assert json_module.loads(route.calls.last.request.content)['options']['overwrite'] is True
    assert runtime.session_links.get(link['id'])['copies'][0]['baselineHash'] == 'hash-ow'


async def test_sync_continues_after_single_copy_timeout(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    first = seed_account(uid='u-22222222')
    second = seed_account(uid='u-33333333')
    link = await create_link(client, source['id'], first['id'])
    payload = link_body(source['id'], second['id'], copy_session='s1-copy-2')
    payload['copies'].insert(0, {'accountId': first['id'], 'sessionId': 's1-copy'})
    link = (await client.post('/api/session-links', json=payload)).json()

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(SYNC_URL).mock(
            side_effect=[httpx.ReadTimeout('slow'), httpx.Response(200, json=sync_payload())]
        )
        body = (
            await client.post(f"/api/session-links/{link['id']}/sync", json={})
        ).json()

    assert body['ok'] is False
    assert body['failed'] == 1
    statuses = {item['accountId']: item['status'] for item in body['results']}
    assert statuses[first['id']] == 'failed'
    assert statuses[second['id']] == 'appended'
    assert body['results'][0]['error']['code'] == 'sync_timeout'
    stored = runtime.session_links.get(link['id'])
    by_account = {item['accountId']: item for item in stored['copies']}
    assert by_account[first['id']]['baselineHash'] is None
    assert by_account[second['id']]['baselineHash'] == 'hash-new'


async def test_sync_copy_conflict_does_not_stop_others(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    first = seed_account(uid='u-22222222')
    second = seed_account(uid='u-33333333')
    payload = link_body(source['id'], first['id'])
    payload['copies'].append({'accountId': second['id'], 'sessionId': 's1-copy-2'})
    link = (await client.post('/api/session-links', json=payload)).json()

    busy = {
        'error': {
            'code': 'session_sync_in_progress',
            'message': '已有客户端变更任务在执行',
            'details': {},
        }
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(SYNC_URL).mock(
            side_effect=[httpx.Response(409, json=busy), httpx.Response(200, json=sync_payload())]
        )
        body = (
            await client.post(f"/api/session-links/{link['id']}/sync", json={})
        ).json()

    assert body['ok'] is False
    assert body['results'][0]['error']['code'] == 'session_sync_in_progress'
    assert body['results'][1]['status'] == 'appended'


async def test_sync_target_account_filter(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    first = seed_account(uid='u-22222222')
    second = seed_account(uid='u-33333333')
    payload = link_body(source['id'], first['id'])
    payload['copies'].append({'accountId': second['id'], 'sessionId': 's1-copy-2'})
    link = (await client.post('/api/session-links', json=payload)).json()

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(SYNC_URL).mock(return_value=httpx.Response(200, json=sync_payload()))
        body = (
            await client.post(
                f"/api/session-links/{link['id']}/sync",
                json={'targetAccountId': second['id']},
            )
        ).json()

    assert len(body['results']) == 1
    assert body['results'][0]['accountId'] == second['id']
    assert route.call_count == 1


async def test_sync_unknown_link_404(client) -> None:
    response = await client.post('/api/session-links/link_missing/sync', json={})
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'link_not_found'


async def test_sync_missing_uid_fails_without_sidecar_call(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    clear_uid(runtime, target['id'])
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        route = mock.post(SYNC_URL).mock(return_value=httpx.Response(200, json=sync_payload()))
        body = (
            await client.post(f"/api/session-links/{link['id']}/sync", json={})
        ).json()
    assert body['ok'] is False
    assert body['results'][0]['error']['code'] == 'missing_uid'
    assert route.call_count == 0


async def test_sync_sidecar_unavailable(client, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    link = await create_link(client, source['id'], target['id'])
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(SYNC_URL).mock(side_effect=httpx.ConnectError('refused'))
        body = (
            await client.post(f"/api/session-links/{link['id']}/sync", json={})
        ).json()
    assert body['ok'] is False
    assert body['results'][0]['error']['code'] == 'sidecar_unavailable'
