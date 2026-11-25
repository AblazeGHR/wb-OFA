"""流式扫描会话日志 + 增量缓存（`data/tokenstats-cache.json`）。

关键行为：

- **逐行流式解析**：`readline` 按行读，坏行（非 JSON / 非对象 / 超长）跳过并计数，
  不中断整个文件；单行上限 `max_line_bytes`，超长行丢弃剩余字节（不把巨型 base64
  读进内存）。
- **增量**：缓存按文件存 `mtimeNs + size + offset`；大小不变且 mtime 不变 → 跳过；
  变大 → 从 offset 续读；变小或同尺寸被改写（mtime 变）→ 从 0 重扫并清空该文件计数。
  最后一行若没有换行（正在写入）则**不消费**，留到下次。
- **去重**：同 source 内内容完全相同的文件（会话复制的常见形态）只计一次，
  用内容 sha256 判定；只对「从头扫过的文件」计算 hash（追加过的文件 hash 不完整，
  不参与去重）。
- **缓存**：原子写（临时文件 + `os.replace`）；损坏/版本不符自动丢弃重建；
  缓存里只有相对路径哈希、文件名、计数与脱敏后的目录名——**没有全路径，也没有正文**。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ..ids import now_iso
from . import sources as source_defs
from . import usage as usage_fields

log = logging.getLogger(__name__)

CACHE_VERSION = 1
#: 单行上限：正常的 assistant 消息行不会超过这个量级；超长行（内嵌图片等）丢弃。
MAX_LINE_BYTES = 8 * 1024 * 1024
#: 单个文件内 day/model/project 维度上限，防异常文件把缓存撑爆。
MAX_DIMENSION_KEYS = 200
OTHER_KEY = '其他'
#: IDE 的 index.json 整文件解析上限。
MAX_JSON_BYTES = 64 * 1024 * 1024


@dataclass
class Counter:
    records: int = 0
    input: int = 0
    output: int = 0
    read: int = 0
    write: int = 0

    def add(self, usage: usage_fields.Usage) -> None:
        self.records += 1
        self.input += usage.input
        self.output += usage.output
        self.read += usage.read
        self.write += usage.write

    def merge(self, other: 'Counter') -> None:
        self.records += other.records
        self.input += other.input
        self.output += other.output
        self.read += other.read
        self.write += other.write

    def to_dict(self) -> dict[str, int]:
        return {
            'records': self.records,
            'input': self.input,
            'output': self.output,
            'read': self.read,
            'write': self.write,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> 'Counter':
        data = raw if isinstance(raw, Mapping) else {}
        return cls(
            records=_int(data.get('records')),
            input=_int(data.get('input')),
            output=_int(data.get('output')),
            read=_int(data.get('read')),
            write=_int(data.get('write')),
        )

    @property
    def total(self) -> int:
        return self.input + self.output + self.write

    def is_empty(self) -> bool:
        return self.records == 0


@dataclass
class SessionCounter(Counter):
    session_id: str = ''
    project: str = ''
    last_ts: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data.update({'sessionId': self.session_id, 'project': self.project, 'lastTs': self.last_ts})
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> 'SessionCounter':
        data = raw if isinstance(raw, Mapping) else {}
        base = Counter.from_dict(data)
        return cls(
            records=base.records,
            input=base.input,
            output=base.output,
            read=base.read,
            write=base.write,
            session_id=str(data.get('sessionId') or '')[:120],
            project=str(data.get('project') or usage_fields.UNKNOWN_PROJECT)[:120],
            last_ts=(
                int(data['lastTs'])
                if isinstance(data.get('lastTs'), (int, float)) and not isinstance(data.get('lastTs'), bool)
                else None
            ),
        )


@dataclass
class FileEntry:
    """单个会话文件的累计计数（增量扫描的可恢复状态）。"""

    key: str
    source: str
    name: str
    mtime_ns: int
    size: int
    offset: int
    sha256: str = ''
    hash_full: bool = False
    errors: int = 0
    project: str = usage_fields.UNKNOWN_PROJECT
    totals: Counter = field(default_factory=Counter)
    days: dict[str, Counter] = field(default_factory=dict)
    day_models: dict[str, dict[str, Counter]] = field(default_factory=dict)
    day_projects: dict[str, dict[str, Counter]] = field(default_factory=dict)
    sessions: dict[str, SessionCounter] = field(default_factory=dict)

    # ── 折叠一条 usage ───────────────────────────────────
    def add_usage(self, usage: usage_fields.Usage, *, day: str | None, model: str, project: str, session_id: str, ts: int | None) -> None:
        self.totals.add(usage)
        if day:
            self._day_counter(day).add(usage)
            self._nested(self.day_models, day, model).add(usage)
            self._nested(self.day_projects, day, project).add(usage)
        session = self.sessions.get(session_id)
        if session is None and len(self.sessions) < MAX_DIMENSION_KEYS:
            session = SessionCounter(session_id=session_id, project=project)
            self.sessions[session_id] = session
        if session is not None:
            session.add(usage)
            if session.project == usage_fields.UNKNOWN_PROJECT and project != usage_fields.UNKNOWN_PROJECT:
                session.project = project
            if ts is not None and (session.last_ts is None or ts > session.last_ts):
                session.last_ts = ts

    def _day_counter(self, day: str) -> Counter:
        counter = self.days.get(day)
        if counter is None:
            if len(self.days) < MAX_DIMENSION_KEYS:
                counter = Counter()
                self.days[day] = counter
            else:
                counter = self.days.setdefault(OTHER_KEY, Counter())
        return counter

    def _nested(self, table: dict[str, dict[str, Counter]], day: str, key: str) -> Counter:
        bucket = table.get(day)
        if bucket is None:
            if len(table) >= MAX_DIMENSION_KEYS:
                bucket = table.setdefault(OTHER_KEY, {})
            else:
                bucket = {}
                table[day] = bucket
        counter = bucket.get(key)
        if counter is None:
            if len(bucket) >= 64:
                counter = bucket.setdefault(OTHER_KEY, Counter())
            else:
                counter = Counter()
                bucket[key] = counter
        return counter

    # ── 序列化 ───────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        return {
            'source': self.source,
            'name': self.name,
            'mtimeNs': self.mtime_ns,
            'size': self.size,
            'offset': self.offset,
            'sha256': self.sha256,
            'hashFull': self.hash_full,
            'errors': self.errors,
            'project': self.project,
            'totals': self.totals.to_dict(),
            'days': {day: counter.to_dict() for day, counter in self.days.items()},
            'dayModels': {
                day: {model: counter.to_dict() for model, counter in models.items()}
                for day, models in self.day_models.items()
            },
            'dayProjects': {
                day: {project: counter.to_dict() for project, counter in projects.items()}
                for day, projects in self.day_projects.items()
            },
            'sessions': {sid: counter.to_dict() for sid, counter in self.sessions.items()},
        }

    @classmethod
    def from_dict(cls, key: str, raw: Any) -> 'FileEntry | None':
        if not isinstance(raw, Mapping):
            return None
        source = str(raw.get('source') or '')
        if not source:
            return None
        entry = cls(
            key=key,
            source=source,
            name=str(raw.get('name') or '')[:120],
            mtime_ns=_int(raw.get('mtimeNs')),
            size=_int(raw.get('size')),
            offset=_int(raw.get('offset')),
            sha256=str(raw.get('sha256') or ''),
            hash_full=bool(raw.get('hashFull')),
            errors=_int(raw.get('errors')),
            project=str(raw.get('project') or usage_fields.UNKNOWN_PROJECT)[:120],
            totals=Counter.from_dict(raw.get('totals')),
        )
        for day, counter in _mapping(raw.get('days')).items():
            entry.days[str(day)[:16]] = Counter.from_dict(counter)
        for day, models in _mapping(raw.get('dayModels')).items():
            entry.day_models[str(day)[:16]] = {
                str(model)[:120]: Counter.from_dict(counter) for model, counter in _mapping(models).items()
            }
        for day, projects in _mapping(raw.get('dayProjects')).items():
            entry.day_projects[str(day)[:16]] = {
                str(project)[:120]: Counter.from_dict(counter)
                for project, counter in _mapping(projects).items()
            }
        for sid, session in _mapping(raw.get('sessions')).items():
            entry.sessions[str(sid)[:120]] = SessionCounter.from_dict(session)
        return entry


@dataclass
class ScanReport:
    started_at: str = ''
    duration_ms: int = 0
    files: int = 0
    changed: int = 0
    unchanged: int = 0
    removed: int = 0
    duplicates: int = 0
    parse_errors: int = 0
    cache_bytes: int = 0
    cache_rebuilt: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            'startedAt': self.started_at,
            'durationMs': self.duration_ms,
            'files': self.files,
            'changed': self.changed,
            'unchanged': self.unchanged,
            'removed': self.removed,
            'duplicates': self.duplicates,
            'parseErrors': self.parse_errors,
            'cacheBytes': self.cache_bytes,
            'cacheRebuilt': self.cache_rebuilt,
        }


def _int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rel_key(path: Path, root: Path) -> str:
    """相对路径的哈希（缓存里不出现真实路径）。"""
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.name
    return hashlib.sha1(rel.encode('utf-8', 'replace')).hexdigest()[:16]


def _fallback_project(path: Path, root: Path) -> str:
    """文件名所在的第一层目录名（脱敏后）；直接放在根下则为「未知项目」。"""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return usage_fields.UNKNOWN_PROJECT
    parts = rel.parts
    if len(parts) >= 2:
        return usage_fields.sanitize_project(parts[0])
    return usage_fields.UNKNOWN_PROJECT


def _session_fallback(path: Path) -> str:
    stem = path.stem.strip()
    return stem[:120] if stem else '未知会话'


class TokenStatsScanner:
    """扫描器：可重复调用 `scan()`，每次只处理变化的文件。"""

    def __init__(
        self,
        cache_path: Path,
        sources: Iterable[source_defs.SourceSpec],
        *,
        max_line_bytes: int = MAX_LINE_BYTES,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.sources = list(sources)
        self.max_line_bytes = max(128, int(max_line_bytes))
        self._clock = clock
        #: 最近一次扫描的完整条目表（service 用它构建快照）。
        self.last_entries: dict[str, FileEntry] = {}

    # ── 缓存 ─────────────────────────────────────────────
    def load_state(self) -> tuple[dict[str, FileEntry], dict[str, Any]]:
        """读缓存；损坏/版本不符返回空状态并标记 `rebuilt`。"""
        meta: dict[str, Any] = {'rebuilt': False, 'exists': self.cache_path.is_file()}
        if not meta['exists']:
            return {}, meta
        try:
            raw = json.loads(self.cache_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            meta['rebuilt'] = True
            return {}, meta
        if not isinstance(raw, Mapping) or raw.get('version') != CACHE_VERSION:
            meta['rebuilt'] = True
            return {}, meta
        entries: dict[str, FileEntry] = {}
        for key, value in _mapping(raw.get('files')).items():
            entry = FileEntry.from_dict(str(key), value)
            if entry is not None:
                entries[entry.key] = entry
        return entries, meta

    def _save_state(self, entries: Mapping[str, FileEntry], report: ScanReport) -> None:
        payload = {
            'version': CACHE_VERSION,
            'generatedAt': now_iso(),
            'files': {key: entry.to_dict() for key, entry in entries.items()},
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_name(self.cache_path.name + '.tmp')
        try:
            with open(tmp, 'wb') as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.cache_path)
            report.cache_bytes = len(data)
        except OSError:
            # 缓存写失败不能拖垮扫描：删掉临时文件，下次再试。
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            log.warning('tokenstats 缓存写入失败（下次重试）')

    # ── 扫描 ─────────────────────────────────────────────
    def scan(self, progress: Callable[[int, int], None] | None = None) -> ScanReport:
        started = self._clock()
        report = ScanReport(started_at=now_iso())
        previous, meta = self.load_state()
        report.cache_rebuilt = bool(meta.get('rebuilt'))

        targets: list[tuple[source_defs.SourceSpec, Path, Path]] = []
        for spec in self.sources:
            for root in spec.roots:
                iterator = (
                    source_defs.iter_jsonl_files(root)
                    if spec.kind == source_defs.JSONL_KIND
                    else source_defs.iter_ide_index_files(root)
                )
                for path in iterator:
                    targets.append((spec, root, path))

        entries: dict[str, FileEntry] = {}
        seen: set[str] = set()
        for index, (spec, root, path) in enumerate(targets, start=1):
            key = f'{spec.key}:{_rel_key(path, root)}'
            if key in seen:
                continue
            seen.add(key)
            entry, changed = self._scan_one(spec, root, path, key, previous.get(key))
            if entry is None:
                continue
            entries[key] = entry
            if changed:
                report.changed += 1
            else:
                report.unchanged += 1
            if progress is not None and (index % 50 == 0 or index == len(targets)):
                progress(index, len(targets))

        report.files = len(entries)
        report.removed = len(set(previous) - set(entries))
        duplicates = self._duplicate_keys(entries)
        report.duplicates = len(duplicates)
        for key in duplicates:
            entries[key].totals = Counter()
            entries[key].days.clear()
            entries[key].day_models.clear()
            entries[key].day_projects.clear()
            entries[key].sessions.clear()
        report.parse_errors = sum(entry.errors for entry in entries.values())
        report.duration_ms = int(max(0.0, self._clock() - started) * 1000)
        self.last_entries = dict(entries)
        self._save_state(entries, report)
        log.info(
            'tokenstats 扫描完成 files=%s changed=%s removed=%s duplicates=%s errors=%s ms=%s',
            report.files,
            report.changed,
            report.removed,
            report.duplicates,
            report.parse_errors,
            report.duration_ms,
        )
        return report

    @staticmethod
    def _duplicate_keys(entries: Mapping[str, FileEntry]) -> set[str]:
        """同 source 内内容完全相同的文件只保留一个（字典序第一个）。"""
        groups: dict[tuple[str, str], list[str]] = {}
        for key in sorted(entries):
            entry = entries[key]
            if entry.hash_full and entry.sha256:
                groups.setdefault((entry.source, entry.sha256), []).append(key)
        duplicates: set[str] = set()
        for keys in groups.values():
            if len(keys) > 1:
                duplicates.update(keys[1:])
        return duplicates

    def _scan_one(
        self,
        spec: source_defs.SourceSpec,
        root: Path,
        path: Path,
        key: str,
        previous: FileEntry | None,
    ) -> tuple[FileEntry | None, bool]:
        try:
            stat = path.stat()
        except OSError:
            return None, False
        if (
            previous is not None
            and previous.mtime_ns == stat.st_mtime_ns
            and previous.size == stat.st_size
            and previous.source == spec.key
        ):
            return previous, False

        if spec.kind == source_defs.JSONL_KIND:
            return self._scan_jsonl(spec, root, path, key, previous, stat), True
        return self._scan_ide(spec, root, path, key, previous, stat), True

    def _scan_jsonl(
        self,
        spec: source_defs.SourceSpec,
        root: Path,
        path: Path,
        key: str,
        previous: FileEntry | None,
        stat: os.stat_result,
    ) -> FileEntry:
        entry = previous
        reset = (
            entry is None
            or stat.st_size < entry.offset
            # 同尺寸但 mtime 变了 = 文件被改写（不是追加），必须从头重扫
            or (stat.st_size == entry.size and entry.size > 0)
        )
        if reset:
            entry = FileEntry(
                key=key,
                source=spec.key,
                name=path.name[:120],
                mtime_ns=stat.st_mtime_ns,
                size=stat.st_size,
                offset=0,
                project=_fallback_project(path, root),
            )
        assert entry is not None
        entry.mtime_ns = stat.st_mtime_ns
        entry.size = stat.st_size
        entry.name = path.name[:120]
        entry.project = _fallback_project(path, root)

        hasher = hashlib.sha256() if entry.offset == 0 else None
        consumed, hash_full = self._consume_jsonl(path, entry, hasher)
        entry.offset = consumed
        if hasher is not None:
            entry.sha256 = hasher.hexdigest()
            entry.hash_full = hash_full and consumed == stat.st_size
        else:
            entry.hash_full = False
        return entry

    def _consume_jsonl(self, path: Path, entry: FileEntry, hasher: Any | None) -> tuple[int, bool]:
        consumed = entry.offset
        hash_full = True
        try:
            with open(path, 'rb') as handle:
                handle.seek(entry.offset)
                while True:
                    line = handle.readline(self.max_line_bytes + 1)
                    if not line:
                        break
                    if not line.endswith(b'\n'):
                        if len(line) > self.max_line_bytes:
                            # 超长行：丢弃剩余字节并记一次坏行
                            entry.errors += 1
                            hash_full = False
                            _discard_until_newline(handle)
                            consumed = handle.tell()
                            continue
                        # 正在写入的半行：不消费，下次从 consumed 继续
                        break
                    consumed = handle.tell()
                    if hasher is not None:
                        hasher.update(line)
                    self._fold_line(entry, line)
        except OSError:
            entry.errors += 1
        return consumed, hash_full

    def _fold_line(self, entry: FileEntry, raw: bytes) -> None:
        line = raw.strip()
        if not line:
            return
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            entry.errors += 1
            return
        if not isinstance(record, dict):
            entry.errors += 1
            return
        usage = usage_fields.extract_usage(record)
        if usage is None:
            return
        ts = usage_fields.extract_timestamp_ms(record)
        day = usage_fields.local_day(ts) if ts is not None else None
        model = usage_fields.extract_model(record)
        project = usage_fields.project_from_record(record) or entry.project
        session_id = usage_fields.extract_session_id(record, _session_fallback(Path(entry.name)))
        entry.add_usage(usage, day=day, model=model, project=project, session_id=session_id, ts=ts)

    def _scan_ide(
        self,
        spec: source_defs.SourceSpec,
        root: Path,
        path: Path,
        key: str,
        previous: FileEntry | None,
        stat: os.stat_result,
    ) -> FileEntry:
        # IDE 的目录层级是 `…/history/<workspace>/<conversation>/index.json`，
        # 项目取 workspace 那一层（脱敏后），比「第一层目录名」有意义。
        workspace = path.parent.parent.name if path.parent.parent else ''
        project = usage_fields.sanitize_project(workspace) or usage_fields.UNKNOWN_PROJECT
        entry = FileEntry(
            key=key,
            source=spec.key,
            name=path.name[:120],
            mtime_ns=stat.st_mtime_ns,
            size=stat.st_size,
            offset=stat.st_size,
            project=project,
        )
        if stat.st_size > MAX_JSON_BYTES:
            entry.errors += 1
            return entry
        try:
            raw = path.read_bytes()
        except OSError:
            entry.errors += 1
            return entry
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            entry.errors += 1
            return entry
        requests = payload.get('requests') if isinstance(payload, Mapping) else None
        if not isinstance(requests, list):
            return entry
        conversation_id = path.parent.name[:120] or _session_fallback(path)
        for request in requests:
            if not isinstance(request, Mapping):
                entry.errors += 1
                continue
            usage_raw = request.get('usage')
            if not isinstance(usage_raw, Mapping):
                continue
            usage = usage_fields.extract_usage({'usage': usage_raw})
            if usage is None:
                continue
            ts = usage_fields.extract_timestamp_ms(
                {'timestamp': request.get('timestamp', request.get('ts', request.get('createdAt')))}
            )
            day = usage_fields.local_day(ts) if ts is not None else None
            model = usage_fields.extract_model(request)
            project = usage_fields.project_from_record(request) or entry.project
            entry.add_usage(
                usage, day=day, model=model, project=project, session_id=conversation_id, ts=ts
            )
        entry.hash_full = False  # IDE 文件不参与重复文件去重
        return entry


def _discard_until_newline(handle) -> None:  # noqa: ANN001 - BinaryIO
    while True:
        chunk = handle.readline(1 << 20)
        if not chunk or chunk.endswith(b'\n'):
            return
