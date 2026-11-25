"""快照构建与查询：把扫描结果折叠成可秒回的聚合视图。

口径（与 wb-switch 一致）：

- `total = input + output + cacheWrite`；`input` 已包含缓存命中，**不再**重复加 `cacheRead`；
- `cacheHitRate = cacheRead / input`（input 为 0 时为 None）；
- 按日聚合用本地时区的 `YYYY-MM-DD`；`days` 窗口含今天，向前数 N-1 天。

只返回聚合数字与脱敏标识：没有正文、没有完整路径、没有会话标题（标题常由
prompt 生成，按隐私约定不返回）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping

from ..ids import now_iso
from .scanner import Counter, FileEntry, SessionCounter
from .usage import UNKNOWN_PROJECT

DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 365
MAX_LIMIT = 500


@dataclass
class Snapshot:
    """一次扫描后的只读聚合（线程间只替换引用，不原地改）。"""

    generated_at: str = ''
    files: int = 0
    parse_errors: int = 0
    totals: Counter = field(default_factory=Counter)
    by_source: dict[str, Counter] = field(default_factory=dict)
    source_files: dict[str, int] = field(default_factory=dict)
    source_errors: dict[str, int] = field(default_factory=dict)
    by_day: dict[str, Counter] = field(default_factory=dict)
    by_day_source: dict[str, dict[str, Counter]] = field(default_factory=dict)
    by_day_model: dict[str, dict[str, Counter]] = field(default_factory=dict)
    by_day_project: dict[str, dict[str, Counter]] = field(default_factory=dict)
    sessions: dict[str, SessionCounter] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return self.files == 0 and self.totals.records == 0


def build_snapshot(entries: Mapping[str, FileEntry], *, generated_at: str | None = None) -> Snapshot:
    snapshot = Snapshot(generated_at=generated_at or now_iso(), files=len(entries))
    for key in sorted(entries):
        entry = entries[key]
        snapshot.parse_errors += entry.errors
        snapshot.totals.merge(entry.totals)
        snapshot.by_source.setdefault(entry.source, Counter()).merge(entry.totals)
        snapshot.source_files[entry.source] = snapshot.source_files.get(entry.source, 0) + 1
        snapshot.source_errors[entry.source] = snapshot.source_errors.get(entry.source, 0) + entry.errors
        for day, counter in entry.days.items():
            snapshot.by_day.setdefault(day, Counter()).merge(counter)
            snapshot.by_day_source.setdefault(day, {}).setdefault(entry.source, Counter()).merge(counter)
        for day, models in entry.day_models.items():
            bucket = snapshot.by_day_model.setdefault(day, {})
            for model, counter in models.items():
                bucket.setdefault(model, Counter()).merge(counter)
        for day, projects in entry.day_projects.items():
            bucket = snapshot.by_day_project.setdefault(day, {})
            for project, counter in projects.items():
                bucket.setdefault(project, Counter()).merge(counter)
        for sid, session in entry.sessions.items():
            session_key = f'{entry.source}:{sid}'
            merged = snapshot.sessions.get(session_key)
            if merged is None:
                snapshot.sessions[session_key] = SessionCounter(
                    records=session.records,
                    input=session.input,
                    output=session.output,
                    read=session.read,
                    write=session.write,
                    session_id=session.session_id,
                    project=session.project,
                    last_ts=session.last_ts,
                )
            else:
                merged.merge(session)
                if merged.project == UNKNOWN_PROJECT and session.project != UNKNOWN_PROJECT:
                    merged.project = session.project
                if session.last_ts is not None and (merged.last_ts is None or session.last_ts > merged.last_ts):
                    merged.last_ts = session.last_ts
    return snapshot


# ── 查询 ────────────────────────────────────────────────
def clamp_days(days: Any) -> int:
    if isinstance(days, bool) or not isinstance(days, int):
        return DEFAULT_DAYS
    return max(MIN_DAYS, min(MAX_DAYS, days))


def clamp_limit(limit: Any, *, default: int = 20) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        return default
    return max(1, min(MAX_LIMIT, limit))


def range_days(days: int, *, today: date | None = None) -> list[str]:
    end = today or date.today()
    return [(end - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]


def counters_dict(counter: Counter | None) -> dict[str, Any]:
    data = counter or Counter()
    hit_rate = (data.read / data.input) if data.input > 0 else None
    return {
        'total': data.total,
        'input': data.input,
        'output': data.output,
        'cacheRead': data.read,
        'cacheWrite': data.write,
        'uncachedInput': max(0, data.input - data.read),
        'records': data.records,
        'cacheHitRate': hit_rate,
    }


def _sum_days(table: Mapping[str, Counter], keys: Iterable[str]) -> Counter:
    result = Counter()
    for day in keys:
        counter = table.get(day)
        if counter is not None:
            result.merge(counter)
    return result


def _sum_nested(table: Mapping[str, Mapping[str, Counter]], keys: Iterable[str]) -> dict[str, Counter]:
    result: dict[str, Counter] = {}
    for day in keys:
        for key, counter in (table.get(day) or {}).items():
            result.setdefault(key, Counter()).merge(counter)
    return result


def _top(groups: Mapping[str, Counter], limit: int) -> list[dict[str, Any]]:
    ordered = sorted(groups.items(), key=lambda item: (-item[1].total, item[0]))
    return [{'key': key, **counters_dict(counter)} for key, counter in ordered[:limit]]


def build_overview(
    snapshot: Snapshot,
    days: int,
    *,
    today: date | None = None,
    top: int = 20,
    source_status: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    window = range_days(days, today=today)
    totals = _sum_days(snapshot.by_day, window)
    per_source: dict[str, Counter] = {}
    for day in window:
        for source, counter in (snapshot.by_day_source.get(day) or {}).items():
            per_source.setdefault(source, Counter()).merge(counter)
    source_rows = []
    for source, counter in sorted(per_source.items(), key=lambda item: (-item[1].total, item[0])):
        source_rows.append(
            {
                'key': source,
                **counters_dict(counter),
                'files': snapshot.source_files.get(source, 0),
                'parseErrors': snapshot.source_errors.get(source, 0),
            }
        )
    # 所有**已配置**的来源都要出现在 overview 里（无数据时给零行）：
    # 运营需要看到「vscode 已配置但本机没有可用数据」，而不是来源直接消失。
    if source_status:
        known = {row['key'] for row in source_rows}
        by_key = {row['key']: row for row in source_rows}
        for status in source_status:
            key = str(status.get('key') or '')
            if not key:
                continue
            if key in known:
                by_key[key]['supported'] = bool(status.get('supported'))
                by_key[key]['reason'] = status.get('reason') or ''
                continue
            source_rows.append(
                {
                    'key': key,
                    **counters_dict(Counter()),
                    'files': int(status.get('files') or 0),
                    'parseErrors': int(status.get('errors') or 0),
                    'supported': bool(status.get('supported')),
                    'reason': status.get('reason') or '',
                }
            )
    else:
        for row in source_rows:
            row.setdefault('supported', True)
            row.setdefault('reason', '')
    models = _sum_nested(snapshot.by_day_model, window)
    projects = _sum_nested(snapshot.by_day_project, window)
    return {
        'generatedAt': snapshot.generated_at,
        'rangeDays': days,
        'from': window[0],
        'to': window[-1],
        'totals': counters_dict(totals),
        'sources': source_rows,
        'models': _top(models, top),
        'projects': _top(projects, top),
        'scan': {
            'files': snapshot.files,
            'parseErrors': snapshot.parse_errors,
        },
    }


def build_daily(snapshot: Snapshot, days: int, *, today: date | None = None) -> dict[str, Any]:
    window = range_days(days, today=today)
    rows = []
    for day in window:
        counter = snapshot.by_day.get(day) or Counter()
        by_source = {
            source: counters_dict(value)
            for source, value in sorted((snapshot.by_day_source.get(day) or {}).items())
        }
        by_model = {
            model: counters_dict(value)
            for model, value in sorted(
                (snapshot.by_day_model.get(day) or {}).items(), key=lambda item: (-item[1].total, item[0])
            )[:10]
        }
        rows.append(
            {
                'date': day,
                **counters_dict(counter),
                'bySource': by_source,
                'byModel': by_model,
            }
        )
    return {
        'generatedAt': snapshot.generated_at,
        'rangeDays': days,
        'from': window[0],
        'to': window[-1],
        'days': rows,
    }


def _session_payload(session: SessionCounter, source: str) -> dict[str, Any]:
    payload = {
        'sessionId': session.session_id,
        'source': source,
        **counters_dict(session),
    }
    payload['project'] = session.project
    if session.last_ts is not None:
        payload['lastUsedAt'] = datetime.fromtimestamp(session.last_ts / 1000).astimezone().isoformat(
            timespec='seconds'
        )
        payload['lastTs'] = session.last_ts
    else:
        payload['lastUsedAt'] = None
        payload['lastTs'] = None
    return payload


def build_sessions(snapshot: Snapshot, limit: int) -> dict[str, Any]:
    rows = []
    for key, session in snapshot.sessions.items():
        source = key.split(':', 1)[0]
        rows.append(_session_payload(session, source))
    rows.sort(key=lambda item: (-int(item['total']), item['sessionId']))
    return {'generatedAt': snapshot.generated_at, 'total': len(rows), 'sessions': rows[:limit]}


def build_projects(snapshot: Snapshot, limit: int) -> dict[str, Any]:
    groups: dict[str, Counter] = {}
    for day_bucket in snapshot.by_day_project.values():
        for project, counter in day_bucket.items():
            groups.setdefault(project, Counter()).merge(counter)
    session_counts: dict[str, int] = {}
    for session in snapshot.sessions.values():
        session_counts[session.project] = session_counts.get(session.project, 0) + 1
    ordered = sorted(groups.items(), key=lambda item: (-item[1].total, item[0]))
    rows = [
        {'name': name, **counters_dict(counter), 'sessions': session_counts.get(name, 0)}
        for name, counter in ordered[:limit]
    ]
    return {'generatedAt': snapshot.generated_at, 'total': len(groups), 'projects': rows}
