"""网关请求日志：`request_logs` 明细 + `usage_daily` / `usage_hourly` 聚合。

约束（docs/DB_SCHEMA.md、docs/ARCHITECTURE.md §5）：

- 写库失败**不影响响应**：全部异常在此层吞掉，只记一条 warning，且日志里只有
  协议/账号/状态码等元数据——**请求与响应正文绝不进日志，也不进 warning**。
- 明细与聚合在同一个事务里写：要么都落，要么都不落，避免「有流水无统计」。
- 聚合键与 schema 一致：日 `YYYY-MM-DD`、时 `YYYY-MM-DDTHH`；时间统一取本地时区
  ISO 字符串的前缀（与 `request_logs.ts` 同源，不会出现跨时区的日界错位）。
- `credit` 暂记 0：上游按账号扣积分，不在响应里给单请求的积分消耗；等
  M3 后续片接上 billing 差额再填真值（不编造数字）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Mapping

from ..db import Database
from ..ids import now_iso

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RequestLogEntry:
    """一条请求流水的只读快照（不含任何正文）。"""

    protocol: str
    model: str = ''
    status_code: int = 200
    key_id: str | None = None
    account_id: str | None = None
    first_token_ms: int | None = None
    total_ms: int | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit: int = 0
    #: 上游给出的单请求真实扣费；0 表示「没拿到」（`creditSource=unknown`）。
    credit: float = 0.0
    #: `credit` 的来源：`usage` = 上游明示；`unknown` = 上游没给（不估算、不冒充 0 扣费）。
    #: 不落库（schema 无此列），但随记账结果一起给日志/测试用。
    credit_source: str = 'unknown'
    client_ip: str = ''
    error_code: str = ''


class RequestLogStore:
    """写 `request_logs` 并累加用量聚合。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    def record(self, entry: RequestLogEntry) -> bool:
        """写一条流水 + 累加日/时聚合。返回是否成功（失败只 warning）。"""
        stamp = _now()
        day = stamp[:10]
        hour = stamp[:13]
        try:
            with self.db.write() as conn:
                conn.execute(
                    'INSERT INTO request_logs (ts, key_id, account_id, protocol, model, status_code,'
                    ' first_token_ms, total_ms, prompt_tokens, completion_tokens, credit, cache_hit,'
                    ' client_ip, error_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (
                        stamp,
                        entry.key_id,
                        entry.account_id,
                        entry.protocol,
                        entry.model or '',
                        int(entry.status_code),
                        _opt_int(entry.first_token_ms),
                        _opt_int(entry.total_ms),
                        int(entry.prompt_tokens),
                        int(entry.completion_tokens),
                        float(entry.credit),
                        int(entry.cache_hit),
                        entry.client_ip or '',
                        entry.error_code or '',
                    ),
                )
                self._bump_usage(conn, 'usage_daily', 'day', day, entry)
                self._bump_usage(conn, 'usage_hourly', 'hour', hour, entry)
            return True
        except Exception as exc:  # noqa: BLE001 - 记账失败不能拖垮请求
            # 只记异常类型与协议/状态：不能把 SQL 参数（可能含正文片段）带进日志。
            log.warning(
                '请求日志写入失败 protocol=%s status=%s err=%s',
                entry.protocol,
                entry.status_code,
                type(exc).__name__,
            )
            return False

    @staticmethod
    def _bump_usage(conn, table: str, bucket_column: str, bucket: str, entry: RequestLogEntry) -> None:  # noqa: ANN001
        conn.execute(
            f'INSERT INTO {table} ({bucket_column}, key_id, model, requests, tokens_in, tokens_out, credits)'
            ' VALUES (?, ?, ?, 1, ?, ?, ?)'
            f' ON CONFLICT({bucket_column}, key_id, model) DO UPDATE SET'
            ' requests = requests + 1,'
            ' tokens_in = tokens_in + excluded.tokens_in,'
            ' tokens_out = tokens_out + excluded.tokens_out,'
            ' credits = credits + excluded.credits',
            (
                bucket,
                entry.key_id or '',
                entry.model or '',
                int(entry.prompt_tokens),
                int(entry.completion_tokens),
                float(entry.credit),
            ),
        )

    # ── 保留期清理 ────────────────────────────────────────
    def purge_before(self, *, ts: str, day: str, hour: str) -> dict[str, int]:
        """删除早于给定边界的明细与聚合，返回各表删除行数。

        时间口径：`request_logs.ts` 是本地时区 ISO 字符串，直接比到秒（截掉偏移）；
        `usage_daily.day` / `usage_hourly.hour` 是本地墙钟前缀，按字符串比较。
        边界采用**严格小于**：正好落在边界上的数据保留。
        """
        deleted: dict[str, int] = {}
        with self.db.write() as conn:
            cursor = conn.execute(
                'DELETE FROM request_logs WHERE substr(ts, 1, 19) < ?', (ts,)
            )
            deleted['request_logs'] = int(cursor.rowcount or 0)
            cursor = conn.execute('DELETE FROM usage_daily WHERE day < ?', (day,))
            deleted['usage_daily'] = int(cursor.rowcount or 0)
            cursor = conn.execute('DELETE FROM usage_hourly WHERE hour < ?', (hour,))
            deleted['usage_hourly'] = int(cursor.rowcount or 0)
        return deleted

    # ── 读（供后续统计片与排障直接复用）─────────────────
    def recent(self, limit: int = 20) -> list[dict[str, object]]:
        rows = self.db.query(
            'SELECT ts, key_id, account_id, protocol, model, status_code, first_token_ms, total_ms,'
            ' prompt_tokens, completion_tokens, cache_hit, client_ip, error_code'
            ' FROM request_logs ORDER BY id DESC LIMIT ?',
            (max(1, int(limit)),),
        )
        return [dict(row) for row in rows]

    def count(self) -> int:
        return int(self.db.scalar('SELECT COUNT(*) FROM request_logs') or 0)


def _now() -> str:
    return now_iso()


def _opt_int(value: int | None) -> int | None:
    return None if value is None else int(value)


def usage_from_upstream(usage: Mapping[str, object] | None) -> dict[str, int]:
    """把上游 `usage` 归一成落库口径（prompt/completion/cached）。"""
    data = usage if isinstance(usage, Mapping) else {}
    prompt = _as_int(data.get('prompt_tokens'))
    completion = _as_int(data.get('completion_tokens'))
    details = data.get('prompt_tokens_details')
    cached = _as_int(details.get('cached_tokens')) if isinstance(details, Mapping) else 0
    if not cached:
        cached = _as_int(data.get('prompt_cache_hit_tokens'))
    return {
        'prompt_tokens': max(0, prompt),
        'completion_tokens': max(0, completion),
        'cached_tokens': max(0, cached),
    }


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
