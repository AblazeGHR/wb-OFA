"""聚合口径：时间窗口、日补零、来源/模型/项目/会话、token 构成。"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from ofa.tokenstats import aggregate
from ofa.tokenstats.aggregate import build_daily, build_overview, build_projects, build_sessions, build_snapshot
from ofa.tokenstats.scanner import TokenStatsScanner

from tokenstats_fixtures import cli_record, cli_spec, now_ms, write_jsonl

DAY_MS = 86_400_000


def build(tmp_path: Path):
    root = tmp_path / 'projects'
    today = now_ms()
    old = today - 40 * DAY_MS
    write_jsonl(
        root / 'proj-a' / 's1.jsonl',
        [
            cli_record(today, input_tokens=100, output_tokens=20, read=40, write=5, model='glm-5.2', session='s1'),
            cli_record(today - DAY_MS, input_tokens=50, output_tokens=10, model='kimi-k3', session='s1'),
        ],
    )
    write_jsonl(
        root / 'proj-b' / 's2.jsonl',
        [
            cli_record(today, input_tokens=30, output_tokens=3, model='glm-5.2', session='s2', cwd='/w/proj-b'),
            cli_record(old, input_tokens=999, output_tokens=1, model='old-model', session='s2', cwd='/w/proj-b'),
        ],
    )
    scanner = TokenStatsScanner(tmp_path / 'cache.json', [cli_spec(root)])
    scanner.scan()
    return build_snapshot(scanner.last_entries), today, old


def test_usage_total_excludes_double_counted_cache(tmp_path: Path) -> None:
    snapshot, _today, _old = build(tmp_path)
    payload = aggregate.counters_dict(snapshot.totals)
    assert payload['total'] == payload['input'] + payload['output'] + payload['cacheWrite']
    assert payload['total'] != payload['input'] + payload['output'] + payload['cacheRead']
    assert payload['uncachedInput'] == payload['input'] - payload['cacheRead']


def test_daily_window_filters_and_zero_fills(tmp_path: Path) -> None:
    snapshot, today, _old = build(tmp_path)
    payload = build_daily(snapshot, 30, today=date.today())
    assert len(payload['days']) == 30
    dates = [row['date'] for row in payload['days']]
    assert dates[-1] == date.today().isoformat()
    assert dates[0] == (date.today() - timedelta(days=29)).isoformat()
    today_row = payload['days'][-1]
    assert today_row['records'] == 2  # 两个项目各一条
    assert today_row['input'] == 130
    assert set(today_row['bySource']) == {'codebuddy-cli'}
    assert 'glm-5.2' in today_row['byModel']
    # 40 天前的记录不在 30 天窗口
    assert all(row['input'] < 900 for row in payload['days'])


def test_overview_respects_range(tmp_path: Path) -> None:
    snapshot, _today, _old = build(tmp_path)
    window = build_overview(snapshot, 30, today=date.today())
    all_time = build_overview(snapshot, 365, today=date.today())
    assert window['rangeDays'] == 30
    assert window['totals']['input'] == 180  # 100 + 50 + 30（不含 40 天前的 999）
    assert all_time['totals']['input'] == 180 + 999
    assert window['totals']['cacheRead'] == 40
    assert window['totals']['cacheHitRate'] == 40 / 180
    assert window['sources'][0]['key'] == 'codebuddy-cli'
    models = {row['key']: row for row in window['models']}
    assert models['glm-5.2']['records'] == 2
    assert 'old-model' not in models
    projects = {row['key']: row for row in window['projects']}
    assert set(projects) == {'example-project', 'proj-b'}


def test_sessions_sorted_without_title(tmp_path: Path) -> None:
    snapshot, _today, _old = build(tmp_path)
    payload = build_sessions(snapshot, 50)
    sessions = payload['sessions']
    # 会话/项目是**全量**口径（不按 days 过滤）：s2 含 40 天前的 999，因此排在前面
    assert [row['sessionId'] for row in sessions] == ['s2', 's1']
    assert sessions[0]['total'] >= sessions[1]['total']
    for row in sessions:
        assert 'title' not in row  # 标题可能由 prompt 生成，不返回
        assert row['source'] == 'codebuddy-cli'
        assert row['lastUsedAt']


def test_projects_limited_and_dir_names_only(tmp_path: Path) -> None:
    snapshot, _today, _old = build(tmp_path)
    payload = build_projects(snapshot, 1)
    assert len(payload['projects']) == 1
    assert payload['projects'][0]['name'] == 'proj-b'
    assert payload['total'] == 2
    assert '/w/' not in payload['projects'][0]['name']


def test_empty_snapshot_is_safe(tmp_path: Path) -> None:
    snapshot = aggregate.Snapshot()
    overview = build_overview(snapshot, 7)
    assert overview['totals']['total'] == 0
    assert overview['totals']['cacheHitRate'] is None
    assert len(build_daily(snapshot, 7)['days']) == 7
    assert build_sessions(snapshot, 10)['sessions'] == []
    assert build_projects(snapshot, 10)['projects'] == []
