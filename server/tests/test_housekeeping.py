"""运维表清理：jobs 保留策略与 api_key_ips 每 key 上限。"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta

from ofa.maintenance import next_run_at


def insert_job(db, job_id: str, created_at: str) -> None:
    with db.write() as conn:
        conn.execute(
            'INSERT INTO jobs (id, type, status, progress, total, message, created_at, updated_at)'
            " VALUES (?, 'checkin.run', 'done', 0, 1, '', ?, ?)",
            (job_id, created_at, created_at),
        )


def insert_key(db, key_id: str) -> None:
    with db.write() as conn:
        conn.execute(
            'INSERT INTO api_keys (id, name, key_hash, prefix, created_at)'
            ' VALUES (?, ?, ?, ?, ?)',
            (key_id, key_id, f'hash-{key_id}', 'ofa_', '2026-01-01T00:00:00+08:00'),
        )


def insert_ip(db, key_id: str, ip: str, last_seen: str) -> None:
    with db.write() as conn:
        conn.execute(
            'INSERT INTO api_key_ips (key_id, ip, first_seen, last_seen) VALUES (?, ?, ?, ?)',
            (key_id, ip, last_seen, last_seen),
        )


def test_jobs_pruned_by_age_and_row_cap(runtime) -> None:
    housekeeping = runtime.housekeeping
    housekeeping.settings = dataclasses.replace(
        housekeeping.settings, jobs_retention_days=30, jobs_max_rows=5
    )
    now = datetime.now().astimezone()
    for index in range(7):  # 最近 7 条
        insert_job(runtime.db, f'job_recent_{index}', (now - timedelta(minutes=index)).isoformat(timespec='seconds'))
    for index in range(3):  # 3 条超过 30 天
        insert_job(
            runtime.db,
            f'job_old_{index}',
            (now - timedelta(days=40 + index)).isoformat(timespec='seconds'),
        )

    result = housekeeping.run_once(now)

    assert result['jobs'] == 5  # 3 条过期 + 2 条超出 5 行上限
    assert runtime.db.scalar('SELECT COUNT(*) FROM jobs') == 5
    kept = {row['id'] for row in runtime.db.query('SELECT id FROM jobs')}
    assert kept == {f'job_recent_{index}' for index in range(5)}
    assert runtime.db.scalar('SELECT COUNT(*) FROM jobs WHERE created_at < ?', (
        (now - timedelta(days=30)).strftime('%Y-%m-%dT%H:%M:%S'),
    )) == 0


def test_api_key_ips_capped_per_key(runtime) -> None:
    housekeeping = runtime.housekeeping
    housekeeping.settings = dataclasses.replace(
        housekeeping.settings, api_key_ips_max_per_key=5
    )
    insert_key(runtime.db, 'key_a')
    insert_key(runtime.db, 'key_b')
    for index in range(8):
        insert_ip(runtime.db, 'key_a', f'10.0.0.{index}', f'2026-01-01T00:00:{index:02d}+08:00')
    insert_ip(runtime.db, 'key_b', '10.1.0.1', '2026-01-01T00:00:01+08:00')
    insert_ip(runtime.db, 'key_b', '10.1.0.2', '2026-01-01T00:00:02+08:00')

    result = housekeeping.run_once()

    assert result['apiKeyIps'] == 3
    assert runtime.db.scalar("SELECT COUNT(*) FROM api_key_ips WHERE key_id = 'key_a'") == 5
    assert runtime.db.scalar("SELECT COUNT(*) FROM api_key_ips WHERE key_id = 'key_b'") == 2
    kept = {
        row['ip']
        for row in runtime.db.query("SELECT ip FROM api_key_ips WHERE key_id = 'key_a'")
    }
    assert kept == {f'10.0.0.{index}' for index in range(3, 8)}  # 最新的 5 个


def test_housekeeping_swallows_errors(runtime, monkeypatch) -> None:
    def broken(_now):
        raise RuntimeError('db locked')

    monkeypatch.setattr(runtime.housekeeping, '_prune_jobs', broken)
    result = runtime.housekeeping.run_once()
    assert result['jobs'] == 0  # 失败按 0 计，不抛出


def test_next_run_at_is_next_0300() -> None:
    now = datetime(2026, 11, 26, 2, 30).astimezone()
    target = next_run_at(now)
    assert (target.hour, target.minute) == (3, 0)
    assert target.date() == now.date()

    later = datetime(2026, 11, 26, 4, 0).astimezone()
    assert next_run_at(later).date() == (later + timedelta(days=1)).date()
