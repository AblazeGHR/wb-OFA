"""CodeBuddy IDE（history/index.json）支持度：有 usage 才统计，没有就标 unsupported。"""
from __future__ import annotations

import json
from pathlib import Path

from ofa.tokenstats.aggregate import build_snapshot
from ofa.tokenstats.scanner import TokenStatsScanner
from ofa.tokenstats.service import TokenStatsService
from ofa.tokenstats.sources import IDE_KIND, SourceSpec

from tokenstats_fixtures import now_ms


def write_index(root: Path, *, workspace: str, conversation: str, requests: list[dict]) -> Path:
    path = root / 'history' / workspace / conversation / 'index.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'conversations': [], 'requests': requests}), encoding='utf-8')
    return path


def build(tmp_path: Path, root: Path) -> tuple[TokenStatsScanner, TokenStatsService]:
    specs = [SourceSpec('codebuddy-ide', IDE_KIND, (root,))]
    cache = tmp_path / 'data' / 'cache.json'
    scanner = TokenStatsScanner(cache, specs)
    return scanner, TokenStatsService(scanner, specs, cache_path=cache)


def test_ide_history_usage_is_parsed(tmp_path: Path) -> None:
    root = tmp_path / 'CodeBuddyExtension' / 'Data'
    ts = now_ms()
    write_index(
        root,
        workspace='my-workspace',
        conversation='conv-1',
        requests=[
            {
                'timestamp': ts,
                'usage': {'inputTokens': 100, 'outputTokens': 20, 'cacheTokens': 30},
            },
            {'usage': {'inputTokens': 10, 'outputTokens': 1}},
            {'noUsage': True},
        ],
    )
    scanner, service = build(tmp_path, root)
    service.scan_sync()
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 2
    assert snapshot.totals.input == 110
    assert snapshot.totals.read == 30
    session = snapshot.sessions['codebuddy-ide:conv-1']
    assert session.project == 'my-workspace'
    assert service.status()['sources'][0]['supported'] is True


def test_ide_without_usage_is_unsupported(tmp_path: Path) -> None:
    root = tmp_path / 'CodeBuddyExtension' / 'Data'
    write_index(root, workspace='ws', conversation='conv-2', requests=[{'noUsage': True}])
    _scanner, service = build(tmp_path, root)
    service.scan_sync()
    status = service.status()
    assert status['sources'][0]['supported'] is False
    assert status['sources'][0]['reason'] == 'no usage fields'


def test_ide_missing_root_is_unsupported(tmp_path: Path) -> None:
    root = tmp_path / 'not-installed' / 'Data'
    _scanner, service = build(tmp_path, root)
    service.scan_sync()
    status = service.status()
    assert status['sources'][0]['supported'] is False
    assert status['sources'][0]['reason'] == 'data dir not found'
