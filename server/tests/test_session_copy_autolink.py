"""复制任务完成后自动建会话关联（job 结果 links）。"""
from __future__ import annotations

import httpx
import respx

from ofa.api.switch import enrich_link_suggestion
from tests.test_api_switch import SIDECAR, sidecar_up, wait_job


def copy_result(source_id: str, target_id: str, sessions: list[str]) -> dict:
    copies = [
        {'sourceId': session, 'newId': f'{session}-copy', 'status': 'copied', 'workspace': 'proj-a'}
        for session in sessions
    ]
    return {
        'ok': True,
        'client': 'workbuddy',
        'fromAccountId': source_id,
        'toAccountId': target_id,
        'copiedCount': len(sessions),
        'errorCount': 0,
        'copies': copies,
        'linkSuggestion': {
            'client': 'workbuddy',
            'sourceAccountId': source_id,
            'copies': [{'accountId': target_id, 'sessionId': f'{session}-copy'} for session in sessions],
        },
    }


def sidecar_job(result: dict) -> dict:
    return {
        'id': 'sjob_copy',
        'type': 'session.copy',
        'status': 'done',
        'progress': 100,
        'total': 100,
        'message': '完成',
        'result': result,
        'error': None,
    }


async def run_copy(client, runtime, source: dict, target: dict, sessions: list[str]) -> dict:
    result = copy_result(source['id'], target['id'], sessions)
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.post(f'{SIDECAR}/sessions/copy').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_copy'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_copy').mock(
            return_value=httpx.Response(200, json=sidecar_job(result))
        )
        accepted = await client.post(
            '/api/sessions/copy',
            json={
                'fromAccountId': source['id'],
                'toAccountId': target['id'],
                'client': 'workbuddy',
                'sessionIds': sessions,
            },
        )
        assert accepted.status_code == 202, accepted.text
        return await wait_job(client, accepted.json()['jobId'])


async def test_copy_auto_creates_link(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    job = await run_copy(client, runtime, source, target, ['s1'])

    assert job['status'] == 'done'
    links = job['result']['links']
    assert len(links) == 1
    link = links[0]
    assert link['sourceAccountId'] == source['id']
    assert link['sourceSessionId'] == 's1'
    assert link['title'] == '会话 s1'
    assert link['copies'][0]['accountId'] == target['id']
    assert link['copies'][0]['sessionId'] == 's1-copy'
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_links') == 1
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_link_copies') == 1
    # 契约要求 linkSuggestion 带 sourceSessionId（sidecar 目前不返回，主服务补齐）
    assert job['result']['linkSuggestion']['sourceSessionId'] == 's1'
    assert job['result']['linkSuggestion']['copies'][0]['sourceId'] == 's1'


async def test_copy_auto_link_is_idempotent(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    first = await run_copy(client, runtime, source, target, ['s1'])
    second = await run_copy(client, runtime, source, target, ['s1'])

    first_id = first['result']['links'][0]['id']
    second_id = second['result']['links'][0]['id']
    assert first_id == second_id
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_links') == 1
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_link_copies') == 1


async def test_multi_session_copy_creates_link_per_session(client, runtime, seed_account) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')
    job = await run_copy(client, runtime, source, target, ['s1', 's2'])

    links = job['result']['links']
    assert len(links) == 2
    assert {link['sourceSessionId'] for link in links} == {'s1', 's2'}
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_links') == 2
    assert runtime.db.scalar('SELECT COUNT(*) FROM session_link_copies') == 2
    # 批量复制：每组 link 自带 sourceSessionId；组级 suggestion 只在同源时才有该字段
    suggestion = job['result']['linkSuggestion']
    assert 'sourceSessionId' not in suggestion
    assert {copy['sourceId'] for copy in suggestion['copies']} == {'s1', 's2'}


def test_enrich_link_suggestion_single_session_fills_source_id() -> None:
    result = {
        'sessionIds': ['s1'],
        'linkSuggestion': {
            'client': 'workbuddy',
            'sourceAccountId': 'acc_a',
            'copies': [{'accountId': 'acc_b', 'sessionId': 's1-copy'}],
        },
        'sidecar': {'result': {'copies': [{'sourceId': 's1', 'newId': 's1-copy', 'status': 'copied'}]}},
    }
    enrich_link_suggestion(result)
    assert result['linkSuggestion']['sourceSessionId'] == 's1'
    assert result['linkSuggestion']['copies'][0]['sourceId'] == 's1'


def test_enrich_link_suggestion_batch_maps_by_source_id() -> None:
    result = {
        'sessionIds': ['s1', 's2'],
        'linkSuggestion': {
            'client': 'workbuddy',
            'sourceAccountId': 'acc_a',
            'copies': [
                {'accountId': 'acc_b', 'sessionId': 's1-copy'},
                {'accountId': 'acc_b', 'sessionId': 's2-copy'},
            ],
        },
        'sidecar': {
            'result': {
                'copies': [
                    {'sourceId': 's1', 'newId': 's1-copy', 'status': 'copied'},
                    {'sourceId': 's2', 'newId': 's2-copy', 'status': 'copied'},
                ]
            }
        },
    }
    enrich_link_suggestion(result)
    assert {copy['sourceId'] for copy in result['linkSuggestion']['copies']} == {'s1', 's2'}
    assert 'sourceSessionId' not in result['linkSuggestion']


async def test_auto_link_failure_does_not_break_copy_job(
    client, runtime, seed_account, monkeypatch
) -> None:
    source = seed_account(uid='u-11111111')
    target = seed_account(uid='u-22222222')

    def broken(_result):
        raise RuntimeError('link store down')

    monkeypatch.setattr(runtime.session_links, 'ensure_from_copy_result', broken)
    job = await run_copy(client, runtime, source, target, ['s1'])

    assert job['status'] == 'done'
    assert 'links' not in job['result']
    assert job['result']['sidecar']['result']['copiedCount'] == 1
