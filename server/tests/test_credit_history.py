"""积分历史：事件/快照窗口过滤、排序、limit 上限与消耗汇总。"""
from __future__ import annotations

from datetime import datetime, timedelta

from ofa.ids import iso_after, now_iso


def insert_event(runtime, account_id: str, at: str, delta: int, after: int, reason: str = 'checkin') -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO credit_events (account_id, delta, before, after, reason, created_at)'
            ' VALUES (?, ?, ?, ?, ?, ?)',
            (account_id, delta, after - delta, after, reason, at),
        )


def insert_snapshot(runtime, account_id: str, at: str, remaining: int, capacity: int) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO credit_snapshots (account_id, remaining, capacity, soonest_expire_at, source, fetched_at)'
            ' VALUES (?, ?, ?, NULL, ?, ?)',
            (account_id, remaining, capacity, 'billing', at),
        )


async def test_history_missing_account_returns_404(client) -> None:
    response = await client.get('/api/accounts/acc_missing/credits/history')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'account_not_found'


async def test_history_empty_account(client, seed_account) -> None:
    account = seed_account()
    body = (await client.get(f"/api/accounts/{account['id']}/credits/history")).json()
    assert body == {
        'events': [],
        'snapshots': [],
        'summary': {'todayUsed': 0, 'weekUsed': 0, 'monthUsed': 0},
    }


def test_history_windows_and_order(runtime, seed_account) -> None:
    account = seed_account()
    now = datetime(2026, 11, 26, 12, 0, 0).astimezone()  # 周四
    insert_event(runtime, account['id'], '2026-11-26T10:00:00+08:00', 50, 150, 'gift')
    insert_event(runtime, account['id'], '2026-11-26T09:00:00+08:00', -10, 90, 'checkin')
    insert_event(runtime, account['id'], '2026-11-24T09:00:00+08:00', -20, 110, 'checkin')
    insert_event(runtime, account['id'], '2026-11-10T09:00:00+08:00', -30, 140, 'checkin')
    insert_event(runtime, account['id'], '2026-10-01T09:00:00+08:00', -999, 999, 'checkin')  # 窗口外
    insert_snapshot(runtime, account['id'], '2026-11-26T09:00:00+08:00', 90, 200)
    insert_snapshot(runtime, account['id'], '2026-11-10T09:00:00+08:00', 140, 200)
    insert_snapshot(runtime, account['id'], '2026-10-01T09:00:00+08:00', 999, 200)

    body = runtime.store.credit_history(account['id'], days=30, now=now)
    assert [item['at'] for item in body['events']] == [
        '2026-11-26T10:00:00+08:00',
        '2026-11-26T09:00:00+08:00',
        '2026-11-24T09:00:00+08:00',
        '2026-11-10T09:00:00+08:00',
    ]
    assert body['events'][1] == {
        'at': '2026-11-26T09:00:00+08:00',
        'delta': -10,
        'reason': 'checkin',
        'remaining': 90,
    }
    assert [item['at'] for item in body['snapshots']] == [
        '2026-11-26T09:00:00+08:00',
        '2026-11-10T09:00:00+08:00',
    ]
    assert body['snapshots'][0] == {
        'at': '2026-11-26T09:00:00+08:00',
        'remaining': 90,
        'capacity': 200,
    }
    # used 只统计负 delta；今天的 +50 不计入
    assert body['summary'] == {'todayUsed': 10, 'weekUsed': 30, 'monthUsed': 60}


def test_history_limit_is_bounded(runtime, seed_account) -> None:
    account = seed_account()
    for index in range(5):
        insert_event(runtime, account['id'], f'2026-11-26T0{index}:00:00+08:00', -1, 100 - index)
    body = runtime.store.credit_history(account['id'], days=30, limit=2)
    assert len(body['events']) == 2
    body = runtime.store.credit_history(account['id'], days=30, limit=5000)
    assert len(body['events']) == 5


async def test_history_api_returns_recent_events(client, runtime, seed_account) -> None:
    account = seed_account()
    insert_event(runtime, account['id'], now_iso(), -12, 88, 'checkin')
    insert_event(runtime, account['id'], iso_after(-10 * 86400), -7, 95, 'checkin')
    insert_snapshot(runtime, account['id'], now_iso(), 88, 200)

    body = (await client.get(f"/api/accounts/{account['id']}/credits/history?days=3")).json()
    assert len(body['events']) == 1
    assert body['events'][0]['delta'] == -12
    assert body['events'][0]['remaining'] == 88
    assert len(body['snapshots']) == 1
    assert body['summary']['todayUsed'] == 12
    assert body['summary']['monthUsed'] >= 12


async def test_history_limit_validation(client, seed_account) -> None:
    account = seed_account()
    response = await client.get(f"/api/accounts/{account['id']}/credits/history?limit=1001")
    assert response.status_code == 422
    response = await client.get(f"/api/accounts/{account['id']}/credits/history?days=0")
    assert response.status_code == 422
