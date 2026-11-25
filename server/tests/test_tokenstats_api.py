"""HTTP API：独立 router（install）的五个端点 + 刷新任务 + 状态。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from conftest import async_client
from ofa.tokenstats.router import install
from ofa.tokenstats.scanner import TokenStatsScanner
from ofa.tokenstats.service import TokenStatsService
from ofa.tokenstats.sources import JSONL_KIND, SourceSpec

from tokenstats_fixtures import cli_record, now_ms, write_jsonl


def build_service(tmp_path: Path, *, extra_missing_root: bool = False) -> TokenStatsService:
    root = tmp_path / 'projects'
    write_jsonl(
        root / 'proj-a' / 's1.jsonl',
        [
            cli_record(now_ms(), input_tokens=100, output_tokens=20, read=10),
            cli_record(now_ms(), input_tokens=50, output_tokens=5, session='s2', cwd='/w/proj-b'),
        ],
    )
    specs = [SourceSpec('codebuddy-cli', JSONL_KIND, (root,))]
    if extra_missing_root:
        specs.append(SourceSpec('workbuddy', JSONL_KIND, (tmp_path / 'missing-workbuddy',)))
    cache = tmp_path / 'data' / 'tokenstats-cache.json'
    scanner = TokenStatsScanner(cache, specs)
    service = TokenStatsService(scanner, specs, cache_path=cache)
    service.scan_sync()
    return service


async def test_overview_and_daily(client, app, tmp_path) -> None:
    install(app, service=build_service(tmp_path))
    overview = await client.get('/api/token-stats/overview?days=30')
    assert overview.status_code == 200
    body = overview.json()
    assert body['totals']['input'] == 150
    assert body['totals']['total'] == 150 + 25
    assert body['sources'][0]['key'] == 'codebuddy-cli'
    assert body['scan']['files'] == 1

    daily = await client.get('/api/token-stats/daily?days=7')
    assert daily.status_code == 200
    days = daily.json()['days']
    assert len(days) == 7
    assert days[-1]['input'] == 150


async def test_sessions_and_projects_limits(client, app, tmp_path) -> None:
    install(app, service=build_service(tmp_path))
    sessions = await client.get('/api/token-stats/sessions?limit=1')
    assert sessions.status_code == 200
    assert len(sessions.json()['sessions']) == 1
    # 会话里没有正文/标题/完整路径
    dumped = str(sessions.json())
    assert '/w/' not in dumped and 'content' not in dumped

    projects = await client.get('/api/token-stats/projects?limit=1')
    assert projects.status_code == 200
    assert len(projects.json()['projects']) == 1


async def test_status_reports_supported_and_missing_sources(client, app, tmp_path) -> None:
    install(app, service=build_service(tmp_path, extra_missing_root=True))
    response = await client.get('/api/token-stats/status')
    assert response.status_code == 200
    body = response.json()
    assert body['ready'] is True
    assert body['scanning'] is False
    rows = {row['key']: row for row in body['sources']}
    assert rows['codebuddy-cli']['supported'] is True
    assert rows['workbuddy']['supported'] is False
    assert rows['workbuddy']['reason'] == 'data dir not found'
    assert body['cache']['exists'] is True
    assert 'cache' in body and 'lastScan' in body


async def test_refresh_returns_job_and_updates_snapshot(client, app, runtime, tmp_path) -> None:
    service = build_service(tmp_path)
    install(app, service=service)
    before = service.snapshot().totals.input

    # 新加一条记录后刷新
    root = tmp_path / 'projects'
    with (root / 'proj-a' / 's1.jsonl').open('a', encoding='utf-8') as handle:
        import json

        handle.write(json.dumps(cli_record(now_ms(), input_tokens=7, output_tokens=1)) + '\n')

    accepted = await client.post('/api/token-stats/refresh')
    assert accepted.status_code == 202
    job_id = accepted.json()['jobId']
    assert job_id.startswith('job_')

    job = None
    for _ in range(100):
        job = runtime.jobs.get(job_id)
        if job and job.get('status') in ('done', 'error'):
            break
        await asyncio.sleep(0.02)
    assert job is not None and job['status'] == 'done', job
    assert job['result']['files'] == 1
    assert service.snapshot().totals.input == before + 7


async def test_first_request_triggers_background_scan(app, runtime, tmp_path) -> None:
    root = tmp_path / 'projects'
    write_jsonl(root / 'p' / 's.jsonl', [cli_record(now_ms(), input_tokens=11)])
    specs = [SourceSpec('codebuddy-cli', JSONL_KIND, (root,))]
    cache = tmp_path / 'data' / 'fresh.json'
    service = TokenStatsService(TokenStatsScanner(cache, specs), specs, cache_path=cache)
    install(app, service=service)
    async with async_client(app) as client:
        response = await client.get('/api/token-stats/overview')
        assert response.status_code == 200
        assert response.json()['totals']['input'] == 0  # 本次不等扫描
        for _ in range(100):
            if service.snapshot().totals.input == 11:
                break
            await asyncio.sleep(0.02)
        assert service.snapshot().totals.input == 11
        again = await client.get('/api/token-stats/overview')
        assert again.json()['totals']['input'] == 11
