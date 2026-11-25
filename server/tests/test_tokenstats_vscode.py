"""VS Code 插件来源（genie-history）：工作区反解、会话解析、跨来源去重、支持度。"""
from __future__ import annotations

import base64
import json
from pathlib import Path

from ofa.tokenstats.aggregate import build_overview, build_snapshot
from ofa.tokenstats.scanner import TokenStatsScanner
from ofa.tokenstats.service import TokenStatsService
from ofa.tokenstats.sources import GENIE_KIND, IDE_KIND, SourceSpec

from tokenstats_fixtures import now_ms

DAY_MS = 86_400_000


def encode_workspace(path: str) -> str:
    return base64.b64encode(path.encode('utf-8')).decode('ascii')


def conversation(
    *,
    conv_id: str = 'conv-1',
    requests: list[dict] | None = None,
    last_message_at: str | None = None,
    model: str | None = None,
) -> dict:
    data: dict = {
        'id': conv_id,
        'type': 'chat',
        'name': '',
        'createdAt': last_message_at or '2026-11-20T10:00:00+08:00',
        'lastMessageAt': last_message_at or '2026-11-20T10:05:00+08:00',
        'requests': requests
        if requests is not None
        else [
            {
                'id': 'req-1',
                'startedAt': now_ms(),
                'usage': {'inputTokens': 100, 'outputTokens': 20, 'cacheTokens': 30},
            }
        ],
    }
    if model:
        data['model'] = model
    return data


def write_genie(root: Path, workspace: str, conversation_id: str, payload: object) -> Path:
    """两种落盘形态二选一：`conversations/<id>/conv.json` 或 `conversations/<id>.json`。"""
    path = root / workspace / 'conversations' / conversation_id / 'conv.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    return path


def build(tmp_path: Path, specs: list[SourceSpec]) -> TokenStatsScanner:
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', specs)
    scanner.scan()
    return scanner


def test_decodes_base64_workspace_to_project_name(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('d:/work/my-app')
    write_genie(root, ws, 'conv-1', conversation())
    scanner = build(tmp_path, [SourceSpec('vscode', GENIE_KIND, (root,))])
    snapshot = build_snapshot(scanner.last_entries)
    project = next(iter(snapshot.by_day_project.values()))['my-app']
    assert project.records == 1
    assert all('d:/work' not in session.project for session in snapshot.sessions.values())


def test_undecodable_workspace_is_unknown(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    write_genie(root, '%%%not-base64%%%', 'conv-1', conversation())
    scanner = build(tmp_path, [SourceSpec('vscode', GENIE_KIND, (root,))])
    snapshot = build_snapshot(scanner.last_entries)
    session = snapshot.sessions['vscode:conv-1']
    assert session.project == '未知项目'


def test_parses_conversation_requests(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('/home/user/repos/agent-lab')
    ts = now_ms()
    write_genie(
        root,
        ws,
        'conv-1',
        conversation(
            requests=[
                {
                    'id': 'req-1',
                    'startedAt': ts,
                    'model': 'glm-5.3',
                    'usage': {'inputTokens': 200, 'outputTokens': 30, 'cacheTokens': 50},
                },
                {
                    'id': 'req-2',
                    'startedAt': ts - DAY_MS,
                    'usage': {'inputTokens': 60, 'outputTokens': 6},
                },
            ]
        ),
    )
    scanner = build(tmp_path, [SourceSpec('vscode', GENIE_KIND, (root,))])
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 2
    assert snapshot.totals.input == 260
    assert snapshot.totals.read == 50
    assert snapshot.sessions['vscode:conv-1'].project == 'agent-lab'
    models = {model for day in snapshot.by_day_model.values() for model in day}
    assert 'glm-5.3' in models
    assert '未知模型' in models


def test_parses_archive_payload(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('/w/archive-proj')
    archive = {
        'lastMessageAt': '2026-11-21T08:00:00+08:00',
        'conversations': [
            conversation(conv_id='conv-a', requests=[{'id': 'r1', 'usage': {'inputTokens': 10, 'outputTokens': 1}}]),
            conversation(conv_id='conv-b', requests=[{'id': 'r2', 'usage': {'inputTokens': 5, 'outputTokens': 1}}]),
        ],
    }
    write_genie(root, ws, 'archive', archive)
    scanner = build(tmp_path, [SourceSpec('vscode', GENIE_KIND, (root,))])
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 2
    assert set(snapshot.sessions) == {'vscode:conv-a', 'vscode:conv-b'}


def test_parses_conversation_file_named_by_id(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('/w/file-form')
    path = root / ws / 'conversations' / 'conv-9.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(conversation(conv_id='conv-9', requests=[
            {'id': 'r1', 'startedAt': now_ms(), 'usage': {'inputTokens': 7, 'outputTokens': 2}}
        ])),
        encoding='utf-8',
    )
    scanner = build(tmp_path, [SourceSpec('vscode', GENIE_KIND, (root,))])
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 1
    assert snapshot.sessions['vscode:conv-9'].records == 1


def test_bad_json_and_usage_without_input(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('/w/bad')
    bad = root / ws / 'conversations' / 'bad.json'
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text('{not json', encoding='utf-8')
    write_genie(
        root,
        ws,
        'conv-ok',
        conversation(requests=[{'id': 'r1', 'usage': {'outputTokens': 5}},
                               {'id': 'r2', 'usage': {'inputTokens': 5, 'outputTokens': 1}}]),
    )
    scanner = build(tmp_path, [SourceSpec('vscode', GENIE_KIND, (root,))])
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.parse_errors == 1
    assert snapshot.totals.records == 1  # 缺 input 的 usage 不算


def test_cross_source_dedup_between_vscode_and_ide(tmp_path: Path) -> None:
    genie_root = tmp_path / 'genie'
    ide_root = tmp_path / 'ide'
    ws = encode_workspace('/w/dedup-proj')
    ts = now_ms()
    request = {
        'id': 'same-req-1',
        'startedAt': ts,
        'usage': {'inputTokens': 100, 'outputTokens': 20},
    }
    write_genie(genie_root, ws, 'conv-same', conversation(conv_id='conv-same', requests=[request]))
    ide_index = ide_root / 'history' / 'ide-ws' / 'conv-same' / 'index.json'
    ide_index.parent.mkdir(parents=True, exist_ok=True)
    ide_index.write_text(
        json.dumps({'requests': [request]}, ensure_ascii=False), encoding='utf-8'
    )
    scanner = TokenStatsScanner(
        tmp_path / 'data' / 'cache.json',
        [
            SourceSpec('vscode', GENIE_KIND, (genie_root,)),
            SourceSpec('codebuddy-ide', IDE_KIND, (ide_root,)),
        ],
    )
    report = scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 1
    assert report.deduped == 1


def test_duplicate_conversation_within_vscode_counted_once(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    request = {'id': 'req-dup', 'startedAt': now_ms(), 'usage': {'inputTokens': 40, 'outputTokens': 4}}
    payload = conversation(conv_id='conv-dup', requests=[request])
    write_genie(root, encode_workspace('/w/a'), 'conv-dup', payload)
    write_genie(root, encode_workspace('/w/b'), 'conv-dup', payload)
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', [SourceSpec('vscode', GENIE_KIND, (root,))])
    scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 1
    assert snapshot.totals.input == 40


def test_cache_has_no_paths_or_prompts(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('d:/secret-user/private-repo')
    secret = 'SECRET-PROMPT-IN-SESSION'
    payload = conversation(
        requests=[{
            'id': 'r1',
            'startedAt': now_ms(),
            'usage': {'inputTokens': 3, 'outputTokens': 1},
            'messages': [{'id': 'm1', 'content': secret}],
        }]
    )
    write_genie(root, ws, 'conv-1', payload)
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', [SourceSpec('vscode', GENIE_KIND, (root,))])
    scanner.scan()
    cached = scanner.cache_path.read_text(encoding='utf-8')
    assert secret not in cached
    assert str(tmp_path) not in cached
    assert 'secret-user' not in cached
    assert ws not in cached  # 连 base64 工作区名都不落缓存


def test_source_status_reports_no_usage_and_missing(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    ws = encode_workspace('/w/empty')
    write_genie(root, ws, 'conv-empty', conversation(requests=[]))
    specs = [
        SourceSpec('vscode', GENIE_KIND, (root,)),
        SourceSpec('vscode-missing', GENIE_KIND, (tmp_path / 'nope',)),
    ]
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', specs)
    service = TokenStatsService(scanner, specs, cache_path=scanner.cache_path)
    service.scan_sync()
    rows = {row['key']: row for row in service.source_status()}
    assert rows['vscode']['supported'] is False
    assert rows['vscode']['reason'] == 'no usage fields'
    assert rows['vscode-missing']['supported'] is False
    assert rows['vscode-missing']['reason'] == 'data dir not found'


def test_overview_lists_configured_sources_without_data(tmp_path: Path) -> None:
    root = tmp_path / 'genie'
    write_genie(root, encode_workspace('/w/data'), 'conv-1', conversation())
    specs = [
        SourceSpec('vscode', GENIE_KIND, (root,)),
        SourceSpec('workbuddy', 'jsonl', (tmp_path / 'missing',)),
    ]
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', specs)
    service = TokenStatsService(scanner, specs, cache_path=scanner.cache_path)
    service.scan_sync()
    payload = build_overview(
        service.snapshot(), 30, source_status=service.source_status()
    )
    rows = {row['key']: row for row in payload['sources']}
    assert rows['vscode']['supported'] is True
    assert rows['workbuddy']['supported'] is False
    assert rows['workbuddy']['total'] == 0


def test_ide_started_at_counts_in_daily_window(tmp_path: Path) -> None:
    """IDE 的真实字段是 `startedAt`：必须落到 day，否则 overview/daily 看不到。"""
    root = tmp_path / 'ide'
    ts = now_ms()
    index = root / 'history' / 'ws' / 'conv-1' / 'index.json'
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(
        json.dumps({'requests': [{'id': 'r1', 'startedAt': ts,
                                  'usage': {'inputTokens': 12, 'outputTokens': 3}}]}),
        encoding='utf-8',
    )
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', [SourceSpec('codebuddy-ide', IDE_KIND, (root,))])
    scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    overview = build_overview(snapshot, 7)
    assert overview['totals']['input'] == 12
    assert sum(row['records'] for row in overview['models']) == 1


def test_ide_model_backfilled_from_workspace_index(tmp_path: Path) -> None:
    root = tmp_path / 'ide'
    workspace = root / 'history' / 'ws'
    (workspace / 'conv-1').mkdir(parents=True)
    (workspace / 'index.json').write_text(
        json.dumps({'conversations': [{'id': 'conv-1', 'selectedModelId': 'kimi-k3'}]}),
        encoding='utf-8',
    )
    (workspace / 'conv-1' / 'index.json').write_text(
        json.dumps({'requests': [{'id': 'r1', 'startedAt': now_ms(),
                                  'usage': {'inputTokens': 9, 'outputTokens': 2}}]}),
        encoding='utf-8',
    )
    scanner = TokenStatsScanner(tmp_path / 'data' / 'cache.json', [SourceSpec('codebuddy-ide', IDE_KIND, (root,))])
    scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    models = {model for day in snapshot.by_day_model.values() for model in day}
    assert models == {'kimi-k3'}
