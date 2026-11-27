"""应用设置（`settings` 表）与输入校验。

只暴露三组键（契约外的运营配置）：
- `scheduler.checkin|keepalive|active`：`enabled` + `times`（本地时间 `HH:MM`）
- `credits.cacheTtlSec` / `credits.staleSec` / `credits.autoRefreshMinutes`
- `autoRotate`：自动轮换（`enabled` / `strategy` / `intervalMinutes` / `target`）

校验失败一律 `SettingsValidationError`（API 层转 422 `invalid_request`）。
写入后通知订阅者（调度器据此热更新），不需要重启服务。
"""
from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .db import Database
from .ids import now_iso

log = logging.getLogger(__name__)

TASK_NAMES = ('checkin', 'keepalive', 'active')
SECTIONS = ('scheduler', 'credits', 'autoRotate')
ROTATE_STRATEGIES = ('soonest', 'richest')
ROTATE_TARGETS = ('cli',)

DEFAULTS: dict[str, Any] = {
    'scheduler': {
        'checkin': {'enabled': True, 'times': ['09:00']},
        'keepalive': {'enabled': True, 'times': ['22:00']},
        'active': {'enabled': False, 'times': ['10:00']},
    },
    'credits': {'cacheTtlSec': 60, 'staleSec': 300, 'autoRefreshMinutes': 0},
    # 自动轮换：按积分策略把 CodeBuddy CLI 的默认账号切到最优账号
    'autoRotate': {
        'enabled': False,
        'strategy': 'soonest',
        'intervalMinutes': 30,
        'target': 'cli',
        'switchWhenRunning': False,
    },
}

_TIME_RE = re.compile(r'^(\d{1,2}):(\d{1,2})$')
_MAX_TIMES = 6


class SettingsValidationError(ValueError):
    """设置非法（422）。`details` 会原样进错误体。"""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


def _normalize_time(raw: Any, field: str) -> str:
    if not isinstance(raw, str):
        raise SettingsValidationError(f'{field} 必须是 "HH:MM" 字符串', {'field': field})
    match = _TIME_RE.match(raw.strip())
    if not match:
        raise SettingsValidationError(f'{field} 格式应为 HH:MM（24 小时制）', {'field': field})
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise SettingsValidationError(f'{field} 时间越界：{raw}', {'field': field})
    return f'{hour:02d}:{minute:02d}'


def _normalize_times(raw: Any, field: str) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise SettingsValidationError(f'{field} 必须是非空数组', {'field': field})
    if len(raw) > _MAX_TIMES:
        raise SettingsValidationError(f'{field} 最多 {_MAX_TIMES} 个时刻', {'field': field})
    seen: list[str] = []
    for index, item in enumerate(raw):
        value = _normalize_time(item, f'{field}[{index}]')
        if value not in seen:
            seen.append(value)
    seen.sort()
    return seen


def _normalize_task_patch(raw: Any, name: str) -> dict[str, Any]:
    field = f'scheduler.{name}'
    if not isinstance(raw, Mapping):
        raise SettingsValidationError(f'{field} 必须是对象', {'field': field})
    unknown = set(raw) - {'enabled', 'times'}
    if unknown:
        raise SettingsValidationError(f'{field} 含未知字段：{", ".join(sorted(unknown))}', {'field': field})
    patch: dict[str, Any] = {}
    if 'enabled' in raw:
        if not isinstance(raw['enabled'], bool):
            raise SettingsValidationError(f'{field}.enabled 必须是布尔值', {'field': f'{field}.enabled'})
        patch['enabled'] = raw['enabled']
    if 'times' in raw:
        patch['times'] = _normalize_times(raw['times'], f'{field}.times')
    return patch


def _normalize_int(raw: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise SettingsValidationError(f'{field} 必须是整数', {'field': field})
    if not (minimum <= raw <= maximum):
        raise SettingsValidationError(f'{field} 必须在 {minimum}..{maximum} 之间', {'field': field})
    return raw


def _normalize_auto_rotate(raw: Any) -> dict[str, Any]:
    field = 'autoRotate'
    if not isinstance(raw, Mapping):
        raise SettingsValidationError(f'{field} 必须是对象', {'field': field})
    unknown = set(raw) - {'enabled', 'strategy', 'intervalMinutes', 'target', 'switchWhenRunning'}
    if unknown:
        raise SettingsValidationError(
            f'{field} 含未知字段：{", ".join(sorted(unknown))}', {'field': field}
        )
    patch: dict[str, Any] = {}
    if 'enabled' in raw:
        if not isinstance(raw['enabled'], bool):
            raise SettingsValidationError(f'{field}.enabled 必须是布尔值', {'field': f'{field}.enabled'})
        patch['enabled'] = raw['enabled']
    if 'strategy' in raw:
        strategy = raw['strategy']
        if not isinstance(strategy, str) or strategy not in ROTATE_STRATEGIES:
            raise SettingsValidationError(
                f"{field}.strategy 只能是 {'/'.join(ROTATE_STRATEGIES)}", {'field': f'{field}.strategy'}
            )
        patch['strategy'] = strategy
    if 'intervalMinutes' in raw:
        patch['intervalMinutes'] = _normalize_int(
            raw['intervalMinutes'], f'{field}.intervalMinutes', 5, 1440
        )
    if 'target' in raw:
        target = raw['target']
        if not isinstance(target, str) or target not in ROTATE_TARGETS:
            raise SettingsValidationError(
                f"{field}.target 目前只支持 {'/'.join(ROTATE_TARGETS)}（不碰 IDE/VS Code/JetBrains）",
                {'field': f'{field}.target'},
            )
        patch['target'] = target
    if 'switchWhenRunning' in raw:
        if not isinstance(raw['switchWhenRunning'], bool):
            raise SettingsValidationError(
                f'{field}.switchWhenRunning 必须是布尔值',
                {'field': f'{field}.switchWhenRunning'},
            )
        patch['switchWhenRunning'] = raw['switchWhenRunning']
    return patch


def normalize_patch(patch: Any) -> dict[str, Any]:
    """把 PUT 请求体校验成「只含合法字段」的嵌套补丁（部分更新）。"""
    if not isinstance(patch, Mapping):
        raise SettingsValidationError('请求体必须是对象')
    unknown_top = set(patch) - set(SECTIONS)
    if unknown_top:
        raise SettingsValidationError(f'未知设置段：{", ".join(sorted(unknown_top))}', {'field': sorted(unknown_top)[0]})

    result: dict[str, Any] = {}
    if 'scheduler' in patch:
        scheduler = patch['scheduler']
        if not isinstance(scheduler, Mapping):
            raise SettingsValidationError('scheduler 必须是对象', {'field': 'scheduler'})
        unknown = set(scheduler) - set(TASK_NAMES)
        if unknown:
            raise SettingsValidationError(
                f'scheduler 含未知任务：{", ".join(sorted(unknown))}', {'field': 'scheduler'}
            )
        section: dict[str, Any] = {}
        for name in TASK_NAMES:
            if name in scheduler:
                section[name] = _normalize_task_patch(scheduler[name], name)
        result['scheduler'] = section
    if 'credits' in patch:
        credits = patch['credits']
        if not isinstance(credits, Mapping):
            raise SettingsValidationError('credits 必须是对象', {'field': 'credits'})
        unknown = set(credits) - {'cacheTtlSec', 'staleSec', 'autoRefreshMinutes'}
        if unknown:
            raise SettingsValidationError(
                f'credits 含未知字段：{", ".join(sorted(unknown))}', {'field': 'credits'}
            )
        section = {}
        if 'cacheTtlSec' in credits:
            section['cacheTtlSec'] = _normalize_int(credits['cacheTtlSec'], 'credits.cacheTtlSec', 0, 3600)
        if 'staleSec' in credits:
            section['staleSec'] = _normalize_int(credits['staleSec'], 'credits.staleSec', 60, 86400)
        if 'autoRefreshMinutes' in credits:
            section['autoRefreshMinutes'] = _normalize_int(
                credits['autoRefreshMinutes'], 'credits.autoRefreshMinutes', 0, 1440
            )
        result['credits'] = section
    if 'autoRotate' in patch:
        result['autoRotate'] = _normalize_auto_rotate(patch['autoRotate'])
    return result


def _deep_merge(base: dict[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _deep_merge(dict(out[key]), value)
        else:
            out[key] = copy.deepcopy(value)
    return out


@dataclass(frozen=True, slots=True)
class TaskSchedule:
    enabled: bool
    times: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AutoRotateConfig:
    enabled: bool
    strategy: str
    interval_minutes: int
    target: str
    switch_when_running: bool = False

    def interval_seconds(self) -> float:
        return float(self.interval_minutes) * 60.0


@dataclass(frozen=True, slots=True)
class SchedulerConfig:
    checkin: TaskSchedule
    keepalive: TaskSchedule
    active: TaskSchedule

    def task(self, name: str) -> TaskSchedule:
        if name not in TASK_NAMES:
            raise KeyError(name)
        return getattr(self, name)

    def enabled_tasks(self) -> list[str]:
        return [name for name in TASK_NAMES if self.task(name).enabled]


class SettingsStore:
    """`settings` 表读写 + 内存快照 + 变更订阅。"""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._snapshot: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self.load()

    # ── 读 ───────────────────────────────────────────────
    def load(self) -> dict[str, Any]:
        snapshot = copy.deepcopy(DEFAULTS)
        for section in SECTIONS:
            row = self.db.query_one('SELECT value_json FROM settings WHERE key = ?', (f'app.{section}',))
            if row is None:
                continue
            try:
                stored = json.loads(row['value_json'])
            except (TypeError, json.JSONDecodeError):
                log.warning('设置段 %s 内容损坏，回退默认值', section)
                continue
            if isinstance(stored, dict):
                snapshot[section] = _deep_merge(snapshot[section], stored)
        self._snapshot = snapshot
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._snapshot)

    def scheduler_config(self) -> SchedulerConfig:
        scheduler = self._snapshot['scheduler']
        return SchedulerConfig(
            checkin=TaskSchedule(
                enabled=bool(scheduler['checkin']['enabled']),
                times=tuple(scheduler['checkin']['times']),
            ),
            keepalive=TaskSchedule(
                enabled=bool(scheduler['keepalive']['enabled']),
                times=tuple(scheduler['keepalive']['times']),
            ),
            active=TaskSchedule(
                enabled=bool(scheduler['active']['enabled']),
                times=tuple(scheduler['active']['times']),
            ),
        )

    def credits_cache_ttl_sec(self) -> int:
        return int(self._snapshot['credits']['cacheTtlSec'])

    def credits_stale_sec(self) -> int:
        return int(self._snapshot['credits']['staleSec'])

    def credits_auto_refresh_minutes(self) -> int:
        """自动刷新积分的间隔（分钟）；0 = 关闭。"""
        return int(self._snapshot['credits']['autoRefreshMinutes'])

    def auto_rotate(self) -> AutoRotateConfig:
        section = self._snapshot['autoRotate']
        return AutoRotateConfig(
            enabled=bool(section['enabled']),
            strategy=str(section['strategy']),
            interval_minutes=int(section['intervalMinutes']),
            target=str(section['target']),
            switch_when_running=bool(section.get('switchWhenRunning', False)),
        )

    # ── 写 ───────────────────────────────────────────────
    def update(self, patch: Any) -> dict[str, Any]:
        normalized = normalize_patch(patch)
        merged = _deep_merge(self._snapshot, normalized)
        stamp = now_iso()
        with self.db.write() as conn:
            for section in SECTIONS:
                conn.execute(
                    'INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)'
                    ' ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,'
                    ' updated_at = excluded.updated_at',
                    (f'app.{section}', json.dumps(merged[section], ensure_ascii=False), stamp),
                )
        self._snapshot = merged
        log.info('设置已更新：%s', ', '.join(sorted(normalized)) or '（空）')
        snapshot = self.snapshot()
        for listener in list(self._listeners):
            try:
                listener(snapshot)
            except Exception:  # noqa: BLE001 - 订阅者异常不能影响设置写入
                log.warning('设置订阅者异常', exc_info=True)
        return snapshot

    def subscribe(self, listener: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe
