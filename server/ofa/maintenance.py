"""本地运维表清理：`jobs` 保留 30 天 / 5000 条，`api_key_ips` 每 key 最多 5000 行。

- 启动先清一次，之后每天 03:00 清一次（与网关日志保留同节奏，但独立循环）；
- 清理失败只记 warning，绝不阻断请求路径或退出；
- 阈值可配（`OFA_JOBS_RETENTION_DAYS` / `OFA_JOBS_MAX_ROWS` / `OFA_API_KEY_IPS_MAX_PER_KEY`）。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any, Callable

from .config import Settings
from .db import Database

log = logging.getLogger(__name__)

CLEANUP_HOUR = 3


def next_run_at(now: datetime) -> datetime:
    target = now.replace(hour=CLEANUP_HOUR, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


class Housekeeping:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._task: asyncio.Task | None = None

    # ── 单次清理 ─────────────────────────────────────────
    def run_once(self, now: datetime | None = None) -> dict[str, int]:
        moment = now or self._clock()
        result = {'jobs': 0, 'apiKeyIps': 0}
        try:
            result['jobs'] = self._prune_jobs(moment)
        except Exception as exc:  # noqa: BLE001 - 清理失败不能影响服务
            log.warning('jobs 清理失败：%s', type(exc).__name__)
        try:
            result['apiKeyIps'] = self._prune_api_key_ips()
        except Exception as exc:  # noqa: BLE001
            log.warning('api_key_ips 清理失败：%s', type(exc).__name__)
        if any(result.values()):
            log.info('运维表已清理：%s', result)
        return result

    def _prune_jobs(self, now: datetime) -> int:
        days = max(1, int(self.settings.jobs_retention_days))
        max_rows = max(1, int(self.settings.jobs_max_rows))
        cutoff = (now - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%S')
        with self.db.write() as conn:
            expired = conn.execute('DELETE FROM jobs WHERE created_at < ?', (cutoff,))
            overflow = conn.execute(
                'DELETE FROM jobs WHERE rowid NOT IN ('
                ' SELECT rowid FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?)',
                (max_rows,),
            )
        return int(expired.rowcount or 0) + int(overflow.rowcount or 0)

    def _prune_api_key_ips(self) -> int:
        cap = max(1, int(self.settings.api_key_ips_max_per_key))
        with self.db.write() as conn:
            cursor = conn.execute(
                'DELETE FROM api_key_ips WHERE rowid IN ('
                ' SELECT rowid FROM ('
                '  SELECT rowid, ROW_NUMBER() OVER ('
                '   PARTITION BY key_id ORDER BY last_seen DESC, rowid DESC'
                '  ) AS rn FROM api_key_ips'
                ' ) WHERE rn > ?)',
                (cap,),
            )
        return int(cursor.rowcount or 0)

    # ── 后台循环 ─────────────────────────────────────────
    def start_background(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run_forever())

    async def aclose(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    async def run_forever(self) -> None:
        self.run_once()
        while True:
            delay = max(1.0, (next_run_at(self._clock()) - self._clock()).total_seconds())
            await asyncio.sleep(delay)
            self.run_once()

    def info(self) -> dict[str, Any]:
        return {
            'jobsRetentionDays': int(self.settings.jobs_retention_days),
            'jobsMaxRows': int(self.settings.jobs_max_rows),
            'apiKeyIpsMaxPerKey': int(self.settings.api_key_ips_max_per_key),
        }
