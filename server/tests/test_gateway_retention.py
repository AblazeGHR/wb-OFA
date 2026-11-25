"""日志保留：启动/每日 03:00 清理，边界严格小于，失败不阻断。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from ofa.gateway.retention import LogRetention, next_run_at

TZ = timezone(timedelta(hours=8))


def insert_log(runtime, ts: str, *, model: str = 'glm-5.2', credit: float = 0) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO request_logs (ts, protocol, model, status_code, prompt_tokens,'
            ' completion_tokens, credit, cache_hit, client_ip, error_code)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (ts, 'chat', model, 200, 1, 1, credit, 0, '127.0.0.1', ''),
        )


def insert_daily(runtime, day: str) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO usage_daily (day, key_id, model, requests, tokens_in, tokens_out, credits)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?)',
            (day, 'k', 'glm-5.2', 1, 1, 1, 0),
        )


def insert_hourly(runtime, hour: str) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO usage_hourly (hour, key_id, model, requests, tokens_in, tokens_out, credits)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?)',
            (hour, 'k', 'glm-5.2', 1, 1, 1, 0),
        )


def test_next_run_at_boundaries() -> None:
    before = datetime(2026, 11, 26, 2, 59, 59, tzinfo=TZ)
    at = datetime(2026, 11, 26, 3, 0, 0, tzinfo=TZ)
    after = datetime(2026, 11, 26, 12, 0, 0, tzinfo=TZ)
    assert next_run_at(before) == datetime(2026, 11, 26, 3, 0, 0, tzinfo=TZ)
    assert next_run_at(at) == datetime(2026, 11, 27, 3, 0, 0, tzinfo=TZ)
    assert next_run_at(after) == datetime(2026, 11, 27, 3, 0, 0, tzinfo=TZ)


def test_purge_keeps_boundary_and_recent(runtime) -> None:
    now = datetime(2026, 11, 26, 12, 0, 0, tzinfo=TZ)
    runtime.gateway.prefs.update({'logRetentionDays': 90})
    insert_log(runtime, '2026-08-28T11:59:59+08:00')  # 早于边界 → 删
    insert_log(runtime, '2026-08-28T12:00:00+08:00')  # 正好边界 → 留
    insert_log(runtime, '2026-11-26T11:00:00+08:00')  # 最近 → 留

    deleted = runtime.gateway.retention.purge_once(now=now)
    assert deleted['request_logs'] == 1
    remaining = [row['ts'] for row in runtime.db.query('SELECT ts FROM request_logs ORDER BY ts')]
    assert remaining == ['2026-08-28T12:00:00+08:00', '2026-11-26T11:00:00+08:00']


def test_purge_usage_tables_by_day_and_hour(runtime) -> None:
    now = datetime(2026, 11, 26, 12, 0, 0, tzinfo=TZ)
    runtime.gateway.prefs.update({'logRetentionDays': 90})
    insert_daily(runtime, '2026-08-27')
    insert_daily(runtime, '2026-08-28')  # 边界当天 → 留
    insert_hourly(runtime, '2026-08-28T11')
    insert_hourly(runtime, '2026-08-28T12')  # 边界小时 → 留

    deleted = runtime.gateway.retention.purge_once(now=now)
    assert deleted['usage_daily'] == 1
    assert deleted['usage_hourly'] == 1
    assert [row['day'] for row in runtime.db.query('SELECT day FROM usage_daily')] == ['2026-08-28']
    assert [row['hour'] for row in runtime.db.query('SELECT hour FROM usage_hourly')] == ['2026-08-28T12']


def test_retention_days_are_configurable(runtime) -> None:
    now = datetime(2026, 11, 26, 12, 0, 0, tzinfo=TZ)
    insert_log(runtime, '2026-11-20T00:00:00+08:00')  # 6 天前

    runtime.gateway.prefs.update({'logRetentionDays': 30})
    assert runtime.gateway.retention.purge_once(now=now)['request_logs'] == 0

    runtime.gateway.prefs.update({'logRetentionDays': 1})
    assert runtime.gateway.retention.purge_once(now=now)['request_logs'] == 1
    assert runtime.gateway.logs.count() == 0


def test_purge_failure_is_swallowed(runtime, monkeypatch) -> None:
    def boom(**_kwargs):  # noqa: ANN003
        raise RuntimeError('db locked')

    monkeypatch.setattr(runtime.gateway.logs, 'purge_before', boom)
    result = runtime.gateway.retention.purge_once(now=datetime(2026, 11, 26, 12, 0, tzinfo=TZ))
    assert result == {}  # 失败返回空，不抛


def test_no_rows_means_no_deletes(runtime) -> None:
    runtime.gateway.prefs.update({'logRetentionDays': 90})
    deleted = runtime.gateway.retention.purge_once(now=datetime(2026, 11, 26, 12, 0, tzinfo=TZ))
    assert deleted == {'request_logs': 0, 'usage_daily': 0, 'usage_hourly': 0}


async def test_run_forever_purges_on_start_and_stops(runtime, monkeypatch) -> None:
    calls: list[int] = []
    original = runtime.gateway.retention.purge_once

    def counting(now=None):  # noqa: ANN001
        calls.append(1)
        return original(now=now)

    monkeypatch.setattr(runtime.gateway.retention, 'purge_once', counting)
    task = asyncio.create_task(runtime.gateway.retention.run_forever())
    for _ in range(50):
        if calls:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls  # 启动先清一次


def test_retention_reads_days_from_store(runtime) -> None:
    runtime.gateway.prefs.update({'logRetentionDays': 3})
    assert runtime.gateway.retention.prefs.log_retention_days() == 3
    assert isinstance(runtime.gateway.retention, LogRetention)
