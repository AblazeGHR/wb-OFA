"""网关运营配置：`settings` 表里的 `gateway.*` 两把键。

刻意**独立于** backend 的 `ofa/settings_store.py`（那边管 `scheduler.*` / `credits.*`，
并在写入后通知调度器热更新）。网关只需要两个键，改动面越小越好：

- `gateway.modelAliases`：`{别名: 真实模型}`，最多 100 条，仅影响**出站**模型名；
- `gateway.logRetentionDays`：日志/用量保留天数，1..365，默认 90。

读写约定：

- 每次读带 5 秒进程内缓存（`/v1` 每个请求都要解析别名，不值得每次查库）；
  `update()` 写成功立即失效缓存，所以同进程内改完立刻生效；
- 校验失败抛 `GatewaySettingsError`（API 层转 422 `invalid_request`，带 `field`）；
- 写入是一个事务：两个键要么都更新，要么都不更新。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..db import Database
from ..ids import now_iso

log = logging.getLogger(__name__)

KEY_ALIASES = 'gateway.modelAliases'
KEY_RETENTION = 'gateway.logRetentionDays'

MAX_ALIASES = 100
MAX_NAME_LEN = 128
RETENTION_MIN_DAYS = 1
RETENTION_MAX_DAYS = 365
DEFAULT_RETENTION_DAYS = 90

#: 读取缓存 TTL（秒）。单进程单用户，5 秒足够挡住每请求一次的查询。
CACHE_TTL_SEC = 5.0


class GatewaySettingsError(ValueError):
    """配置非法（422）。`details` 原样进错误体。"""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


def _clean_name(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str):
        raise GatewaySettingsError(f'{field_name} 必须是字符串', {'field': field_name})
    value = raw.strip()
    if not value:
        raise GatewaySettingsError(f'{field_name} 不能为空', {'field': field_name})
    if len(value) > MAX_NAME_LEN:
        raise GatewaySettingsError(
            f'{field_name} 超过 {MAX_NAME_LEN} 字符', {'field': field_name}
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise GatewaySettingsError(f'{field_name} 含控制字符', {'field': field_name})
    return value


def normalize_aliases(raw: Any) -> dict[str, str]:
    """校验别名表：`{alias: target}`，最多 100 条，键值都是短字符串。"""
    if not isinstance(raw, Mapping):
        raise GatewaySettingsError('gateway.modelAliases 必须是对象', {'field': 'modelAliases'})
    if len(raw) > MAX_ALIASES:
        raise GatewaySettingsError(
            f'别名最多 {MAX_ALIASES} 条（当前 {len(raw)} 条）', {'field': 'modelAliases'}
        )
    aliases: dict[str, str] = {}
    for key, value in raw.items():
        alias = _clean_name(key, f'modelAliases.{key}')
        target = _clean_name(value, f'modelAliases.{alias}')
        aliases[alias] = target
    return aliases


def normalize_retention(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise GatewaySettingsError(
            'gateway.logRetentionDays 必须是整数', {'field': 'logRetentionDays'}
        )
    if not (RETENTION_MIN_DAYS <= raw <= RETENTION_MAX_DAYS):
        raise GatewaySettingsError(
            f'gateway.logRetentionDays 必须在 {RETENTION_MIN_DAYS}..{RETENTION_MAX_DAYS} 之间',
            {'field': 'logRetentionDays'},
        )
    return raw


@dataclass
class GatewaySettings:
    """一次性读出的配置快照。"""

    model_aliases: dict[str, str] = field(default_factory=dict)
    log_retention_days: int = DEFAULT_RETENTION_DAYS

    def resolve(self, model: str) -> tuple[str, str | None]:
        """返回 `(真实模型, 命中的别名)`；别名只做**精确**匹配（区分大小写）。"""
        name = (model or '').strip()
        target = self.model_aliases.get(name)
        if target and target != name:
            return target, name
        return name, None

    def as_dict(self) -> dict[str, Any]:
        return {
            'modelAliases': dict(self.model_aliases),
            'logRetentionDays': int(self.log_retention_days),
        }


class GatewaySettingsStore:
    """`settings` 表里 `gateway.*` 键的读写（独立模块，不碰 backend 设置）。"""

    def __init__(self, db: Database, *, cache_ttl_sec: float = CACHE_TTL_SEC) -> None:
        self.db = db
        self._cache: GatewaySettings | None = None
        self._cached_at = 0.0
        self._ttl = max(0.0, float(cache_ttl_sec))

    # ── 读 ───────────────────────────────────────────────
    def load(self, *, force: bool = False) -> GatewaySettings:
        now = time.monotonic()
        if not force and self._cache is not None and now - self._cached_at <= self._ttl:
            return self._cache
        aliases: dict[str, str] = {}
        retention = DEFAULT_RETENTION_DAYS
        rows = self.db.query(
            'SELECT key, value_json FROM settings WHERE key IN (?, ?)', (KEY_ALIASES, KEY_RETENTION)
        )
        for row in rows:
            key = str(row['key'])
            try:
                value = json.loads(row['value_json'])
            except (TypeError, ValueError):
                # 坏值不能拖垮每个 /v1 请求：退回默认值并留一条 warning。
                log.warning('设置值不是合法 JSON，已忽略 key=%s', key)
                continue
            if key == KEY_ALIASES:
                try:
                    aliases = normalize_aliases(value)
                except GatewaySettingsError as exc:
                    log.warning('别名配置非法，已忽略：%s', exc.message)
            elif key == KEY_RETENTION:
                try:
                    retention = normalize_retention(value)
                except GatewaySettingsError as exc:
                    log.warning('保留天数配置非法，已忽略：%s', exc.message)
        snapshot = GatewaySettings(model_aliases=aliases, log_retention_days=retention)
        self._cache = snapshot
        self._cached_at = now
        return snapshot

    def resolve(self, model: str) -> tuple[str, str | None]:
        return self.load().resolve(model)

    def model_aliases(self) -> dict[str, str]:
        return dict(self.load().model_aliases)

    def log_retention_days(self) -> int:
        return int(self.load().log_retention_days)

    # ── 写 ───────────────────────────────────────────────
    def update(self, patch: Mapping[str, Any]) -> GatewaySettings:
        """部分更新（只允许 modelAliases / logRetentionDays），返回更新后的完整配置。"""
        if not isinstance(patch, Mapping):
            raise GatewaySettingsError('请求体必须是对象')
        unknown = set(patch) - {'modelAliases', 'logRetentionDays'}
        if unknown:
            first = sorted(str(item) for item in unknown)[0]
            raise GatewaySettingsError(f'未知设置项：{first}', {'field': first})

        current = self.load(force=True)
        aliases = current.model_aliases
        retention = current.log_retention_days
        if 'modelAliases' in patch:
            aliases = normalize_aliases(patch['modelAliases'])
        if 'logRetentionDays' in patch:
            retention = normalize_retention(patch['logRetentionDays'])

        stamp = now_iso()
        with self.db.write() as conn:
            for key, value in ((KEY_ALIASES, aliases), (KEY_RETENTION, retention)):
                conn.execute(
                    'INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)'
                    ' ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,'
                    ' updated_at = excluded.updated_at',
                    (key, json.dumps(value, ensure_ascii=False), stamp),
                )
        snapshot = GatewaySettings(model_aliases=aliases, log_retention_days=retention)
        self._cache = snapshot
        self._cached_at = time.monotonic()
        log.info('网关设置已更新 aliases=%s retentionDays=%s', len(aliases), retention)
        return snapshot

    def invalidate(self) -> None:
        self._cache = None
        self._cached_at = 0.0
