"""`scheduler_runs` 持久化：调度槽的完成/失败/重试状态。

为什么要落库：进程重启后 `Scheduler` 的内存状态全部丢失。只有落库才能回答
「今天这个 09:00 的槽到底跑过没有」，进而决定启动时该补跑还是跳过。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from .db import Database
from .ids import now_iso
from .security.redact import scrub

log = logging.getLogger(__name__)

STATUS_RUNNING = 'running'
STATUS_RETRYING = 'retrying'
STATUS_DONE = 'done'
STATUS_FAILED = 'failed'
STATUS_SKIPPED = 'skipped'
# 终态：不再补跑、不再重试
COMPLETE_STATUSES = frozenset({STATUS_DONE, STATUS_FAILED, STATUS_SKIPPED})

_MAX_ERROR_CHARS = 300


def slot_date(slot: datetime) -> str:
    return slot.date().isoformat()


def slot_time(slot: datetime) -> str:
    return slot.strftime('%H:%M')


class SchedulerRunStore:
    """调度槽记录。`db=None` 时退化为进程内字典（仅供使用假 jobs 的单元测试）。"""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db
        self._memory: dict[tuple[str, str, str], dict[str, Any]] = {}

    def _key(self, task: str, slot: datetime) -> tuple[str, str, str]:
        return (task, slot_date(slot), slot_time(slot))

    def get(self, task: str, slot: datetime) -> dict[str, Any] | None:
        key = self._key(task, slot)
        if self.db is None:
            record = self._memory.get(key)
            return None if record is None else dict(record)
        row = self.db.query_one(
            'SELECT task, slot_date, slot_time, status, attempts, last_error, updated_at'
            ' FROM scheduler_runs WHERE task = ? AND slot_date = ? AND slot_time = ?',
            key,
        )
        return None if row is None else dict(row)

    def upsert(
        self,
        task: str,
        slot: datetime,
        status: str,
        *,
        attempts: int = 0,
        last_error: str | None = None,
    ) -> None:
        stamp = now_iso()
        safe_error = scrub(last_error or '')[:_MAX_ERROR_CHARS] or None
        key = self._key(task, slot)
        if self.db is None:
            self._memory[key] = {
                'task': key[0],
                'slot_date': key[1],
                'slot_time': key[2],
                'status': status,
                'attempts': int(attempts),
                'last_error': safe_error,
                'updated_at': stamp,
            }
            return
        with self.db.write() as conn:
            conn.execute(
                'INSERT INTO scheduler_runs'
                ' (task, slot_date, slot_time, status, attempts, last_error, updated_at)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)'
                ' ON CONFLICT(task, slot_date, slot_time) DO UPDATE SET'
                ' status = excluded.status, attempts = excluded.attempts,'
                ' last_error = excluded.last_error, updated_at = excluded.updated_at',
                (key[0], key[1], key[2], status, int(attempts), safe_error, stamp),
            )

    def list_day(self, task: str, day: str) -> list[dict[str, Any]]:
        if self.db is None:
            rows = [
                dict(record)
                for (name, date_text, _time), record in self._memory.items()
                if name == task and date_text == day
            ]
            return sorted(rows, key=lambda item: item['slot_time'])
        rows = self.db.query(
            'SELECT task, slot_date, slot_time, status, attempts, last_error, updated_at'
            ' FROM scheduler_runs WHERE task = ? AND slot_date = ? ORDER BY slot_time ASC',
            (task, day),
        )
        return [dict(row) for row in rows]

    def is_complete(self, task: str, slot: datetime) -> bool:
        record = self.get(task, slot)
        return bool(record and record.get('status') in COMPLETE_STATUSES)
