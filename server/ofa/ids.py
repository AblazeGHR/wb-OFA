"""ID 与时间工具。

- ID 形态：`acc_<ulid>` / `flow_<ulid>` / `job_<ulid>`（契约与 DB_SCHEMA 一致）。
- 时间统一 ISO 8601 带时区，由应用层生成（DB_SCHEMA 约定）。
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

_CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'


def ulid(now: float | None = None) -> str:
    """26 字符 ULID：48 位毫秒时间戳 + 80 位随机，Crockford base32。"""
    ts_ms = int((time.time() if now is None else now) * 1000)
    ts_part = [''] * 10
    value = ts_ms
    for idx in range(9, -1, -1):
        ts_part[idx] = _CROCKFORD[value & 31]
        value >>= 5
    rand_part = ''.join(_CROCKFORD[b & 31] for b in os.urandom(16))[:16]
    return ''.join(ts_part) + rand_part


def new_id(prefix: str) -> str:
    """生成 `<prefix>_<ulid>`。"""
    return f'{prefix}_{ulid()}'


def now_iso() -> str:
    """当前时刻，ISO 8601 带本地时区偏移（秒精度）。"""
    return datetime.now().astimezone().isoformat(timespec='seconds')


def iso_from_epoch(epoch: float) -> str:
    """epoch 秒 → ISO 8601（本地时区偏移）。"""
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).astimezone().isoformat(timespec='seconds')


def iso_after(seconds: float) -> str:
    return (datetime.now().astimezone() + timedelta(seconds=seconds)).isoformat(timespec='seconds')


def parse_iso(raw: str | None) -> datetime | None:
    """解析 ISO 8601；无时区按本地时区补全。解析失败返回 None。"""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def seconds_since(raw: str | None) -> float | None:
    """`raw` 距今多少秒（过去为正）；无法解析返回 None。"""
    dt = parse_iso(raw)
    if dt is None:
        return None
    return (datetime.now().astimezone() - dt).total_seconds()


def is_past(raw: str | None) -> bool:
    """该 ISO 时刻是否已过（解析失败视为已过，避免无限等待）。"""
    dt = parse_iso(raw)
    if dt is None:
        return True
    return dt <= datetime.now().astimezone()
