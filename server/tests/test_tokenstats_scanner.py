"""扫描器：流式解析、坏行计数、增量追加、截断、去重、缓存恢复。"""
from __future__ import annotations

import json
from pathlib import Path

from ofa.tokenstats import usage as usage_fields
from ofa.tokenstats.aggregate import build_snapshot
from ofa.tokenstats.scanner import TokenStatsScanner

from tokenstats_fixtures import cli_record, cli_spec, now_ms, write_jsonl


def make_scanner(tmp_path: Path, roots: list[Path], **kwargs) -> TokenStatsScanner:
    specs = [cli_spec(root) for root in roots]
    return TokenStatsScanner(tmp_path / 'data' / 'tokenstats-cache.json', specs, **kwargs)


def snapshot_of(scanner: TokenStatsScanner):
    scanner.scan()
    return build_snapshot(scanner.last_entries)


def test_parses_message_usage_and_metadata(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    write_jsonl(root / 'proj-a' / 'sess-1.jsonl', [cli_record(ts, input_tokens=100, output_tokens=20, read=30)])
    snapshot = snapshot_of(make_scanner(tmp_path, [root]))
    assert snapshot.totals.records == 1
    assert (snapshot.totals.input, snapshot.totals.output, snapshot.totals.read) == (100, 20, 30)
    day = usage_fields.local_day(ts)
    assert snapshot.by_day[day].records == 1
    session = snapshot.sessions['codebuddy-cli:sess-1']
    assert session.project == 'example-project'
    assert session.last_ts == ts


def test_usage_priority_message_over_provider_and_top_level(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    record = cli_record(ts, input_tokens=10, output_tokens=1)
    record['providerData'] = {'usage': {'input_tokens': 999, 'output_tokens': 999}}
    record['usage'] = {'input_tokens': 888, 'output_tokens': 888}
    write_jsonl(root / 'p' / 's.jsonl', [record])
    snapshot = snapshot_of(make_scanner(tmp_path, [root]))
    assert snapshot.totals.input == 10
    assert snapshot.totals.output == 1


def test_cache_aliases_flat_and_nested(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    nested = cli_record(ts, input_tokens=50, output_tokens=5)
    nested['message']['usage'] = {
        'input_tokens': 50,
        'output_tokens': 5,
        'prompt_tokens_details': {'cached_tokens': 20},
    }
    flat = cli_record(ts + 1, input_tokens=30, output_tokens=2)
    flat['message']['usage'] = {'input_tokens': 30, 'output_tokens': 2, 'prompt_cache_hit_tokens': 7}
    write_jsonl(root / 'p' / 's.jsonl', [nested, flat])
    snapshot = snapshot_of(make_scanner(tmp_path, [root]))
    assert snapshot.totals.read == 27


def test_bad_lines_are_skipped_and_counted(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    write_jsonl(
        root / 'p' / 's.jsonl',
        [cli_record(ts, input_tokens=10, output_tokens=1), 'not-json', '[1,2]', ''],
    )
    scanner = make_scanner(tmp_path, [root])
    report = scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 1
    assert report.parse_errors == 2  # 非 JSON + 非对象；空行不算
    assert snapshot.parse_errors == 2


def test_empty_file_is_fine(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    (root / 'p').mkdir(parents=True)
    (root / 'p' / 'empty.jsonl').write_text('', encoding='utf-8')
    scanner = make_scanner(tmp_path, [root])
    report = scanner.scan()
    assert report.files == 1
    assert report.parse_errors == 0
    assert build_snapshot(scanner.last_entries).totals.records == 0


def test_oversized_line_is_dropped_and_counted(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    big = json.dumps(cli_record(ts, input_tokens=1, output_tokens=1, prompt='x' * 2000))
    write_jsonl(root / 'p' / 's.jsonl', [big, cli_record(ts, input_tokens=7, output_tokens=3)])
    scanner = make_scanner(tmp_path, [root], max_line_bytes=400)
    report = scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert report.parse_errors == 1
    assert snapshot.totals.records == 1
    assert snapshot.totals.input == 7


def test_incremental_append_counts_once(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    path = root / 'p' / 's.jsonl'
    ts = now_ms()
    write_jsonl(path, [cli_record(ts, input_tokens=10, output_tokens=1)])
    scanner = make_scanner(tmp_path, [root])
    assert snapshot_of(scanner).totals.input == 10

    with path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(cli_record(ts + 1000, input_tokens=5, output_tokens=2)) + '\n')
    report = scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert report.changed == 1
    assert snapshot.totals.records == 2
    assert snapshot.totals.input == 15  # 不重复计老记录

    report_again = scanner.scan()
    assert report_again.changed == 0 and report_again.unchanged == 1
    assert build_snapshot(scanner.last_entries).totals.input == 15


def test_truncation_resets_counts(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    path = root / 'p' / 's.jsonl'
    ts = now_ms()
    write_jsonl(path, [cli_record(ts, input_tokens=10), cli_record(ts, input_tokens=20)])
    scanner = make_scanner(tmp_path, [root])
    assert snapshot_of(scanner).totals.input == 30

    write_jsonl(path, [cli_record(ts, input_tokens=3)])
    scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert snapshot.totals.records == 1
    assert snapshot.totals.input == 3


def test_unchanged_file_is_not_reparsed(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / 'projects'
    write_jsonl(root / 'p' / 's.jsonl', [cli_record(now_ms(), input_tokens=10)])
    scanner = make_scanner(tmp_path, [root])
    scanner.scan()
    calls = {'count': 0}
    original = scanner._fold_line

    def counting(entry, raw):  # noqa: ANN001
        calls['count'] += 1
        return original(entry, raw)

    monkeypatch.setattr(scanner, '_fold_line', counting)
    report = scanner.scan()
    assert report.changed == 0
    assert calls['count'] == 0


def test_deleted_file_drops_from_snapshot(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    keep = write_jsonl(root / 'p' / 'keep.jsonl', [cli_record(now_ms(), input_tokens=10)])
    gone = write_jsonl(root / 'p' / 'gone.jsonl', [cli_record(now_ms(), input_tokens=5)])
    scanner = make_scanner(tmp_path, [root])
    assert snapshot_of(scanner).totals.input == 15
    gone.unlink()
    report = scanner.scan()
    assert report.removed == 1
    assert build_snapshot(scanner.last_entries).totals.input == 10
    assert keep.exists()


def test_duplicate_files_counted_once(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    record = cli_record(ts, input_tokens=10, output_tokens=2)
    write_jsonl(root / 'p' / 'original.jsonl', [record])
    write_jsonl(root / 'p' / 'copy.jsonl', [record])  # 会话复制的常见形态：整文件复制
    scanner = make_scanner(tmp_path, [root])
    report = scanner.scan()
    snapshot = build_snapshot(scanner.last_entries)
    assert report.duplicates == 1
    assert snapshot.totals.records == 1
    assert snapshot.totals.input == 10


def test_cache_roundtrip_and_corruption_rebuild(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    write_jsonl(root / 'p' / 's.jsonl', [cli_record(now_ms(), input_tokens=42)])
    scanner = make_scanner(tmp_path, [root])
    assert snapshot_of(scanner).totals.input == 42

    # 新实例读缓存：内容一致（不重新解析也能出数）
    second = make_scanner(tmp_path, [root])
    entries, meta = second.load_state()
    assert meta['rebuilt'] is False
    assert build_snapshot(entries).totals.input == 42

    # 缓存损坏 → 丢弃重建，不抛
    scanner.cache_path.write_text('{broken', encoding='utf-8')
    third = make_scanner(tmp_path, [root])
    report = third.scan()
    assert report.cache_rebuilt is True
    assert build_snapshot(third.last_entries).totals.input == 42


def test_cache_has_no_paths_or_prompts(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    secret = 'MY-SECRET-PROMPT-42'
    write_jsonl(
        root / 'Users-alice-secret-project' / 's.jsonl',
        [cli_record(now_ms(), input_tokens=1, prompt=secret, cwd='')],
    )
    scanner = make_scanner(tmp_path, [root])
    scanner.scan()
    cached = scanner.cache_path.read_text(encoding='utf-8')
    assert secret not in cached
    assert str(tmp_path) not in cached
    assert 'alice' not in cached
    snapshot = build_snapshot(scanner.last_entries)
    # 编码绝对路径的目录名被脱敏成「未知项目」
    assert snapshot.sessions['codebuddy-cli:sess-1'].project == usage_fields.UNKNOWN_PROJECT
    assert 'alice' not in json.dumps(snapshot.sessions, ensure_ascii=False, default=str)


def test_subagents_dir_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    ts = now_ms()
    write_jsonl(root / 'p' / 'main.jsonl', [cli_record(ts, input_tokens=10)])
    write_jsonl(root / 'p' / 'subagents' / 'agent.jsonl', [cli_record(ts, input_tokens=99)])
    scanner = make_scanner(tmp_path, [root])
    report = scanner.scan()
    assert report.files == 1
    assert build_snapshot(scanner.last_entries).totals.input == 10


def test_partial_last_line_is_deferred(tmp_path: Path) -> None:
    root = tmp_path / 'projects'
    path = root / 'p' / 's.jsonl'
    ts = now_ms()
    write_jsonl(path, [cli_record(ts, input_tokens=10)], trailing_newline=False)
    scanner = make_scanner(tmp_path, [root])
    scanner.scan()
    assert build_snapshot(scanner.last_entries).totals.records == 0  # 半行不消费

    with path.open('a', encoding='utf-8') as handle:
        handle.write('\n')
    scanner.scan()
    assert build_snapshot(scanner.last_entries).totals.records == 1
