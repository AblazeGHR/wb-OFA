"""轮询 sidecar 任务（`GET /jobs/{id}`）直到终态。

切号 API、会话复制与自动轮换共用同一套超时/错误语义：
- 任务丢失（sidecar 重启，内存任务清空）→ `SidecarJobLost`；
- 任务失败 → `SidecarJobFailed`（带 sidecar 的错误码/明细）；
- 超过预算 → `SidecarJobTimeout`。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from .client import SidecarClient, SidecarError


class SidecarJobError(Exception):
    code = 'sidecar_job_error'

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class SidecarJobLost(SidecarJobError):
    code = 'sidecar_job_lost'


class SidecarJobTimeout(SidecarJobError):
    code = 'sidecar_job_timeout'


class SidecarJobFailed(SidecarJobError):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, details)
        self.code = code or 'sidecar_job_failed'


ProgressFn = Callable[[dict[str, Any]], None]


async def poll_job(
    client: SidecarClient,
    job_id: str,
    *,
    timeout: float,
    interval: float,
    on_progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """阻塞到 sidecar 任务进入 done/error 或超时。返回 done 的任务对象。"""
    deadline = time.monotonic() + float(timeout)
    step = max(0.02, float(interval))
    while True:
        try:
            job = await client.job(job_id)
        except SidecarError as exc:
            if exc.code in ('job_not_found', 'not_found'):
                raise SidecarJobLost(exc.message, exc.details) from None
            raise SidecarJobFailed(exc.code, exc.message, exc.details) from None

        if on_progress is not None:
            on_progress(job)

        status = str(job.get('status') or '')
        if status == 'done':
            return job
        if status == 'error':
            error = job.get('error') if isinstance(job.get('error'), dict) else {}
            details = error.get('details') if isinstance(error.get('details'), dict) else {}
            raise SidecarJobFailed(
                str(error.get('code') or 'sidecar_job_failed'),
                str(error.get('message') or 'sidecar 任务失败'),
                details,
            )
        if time.monotonic() >= deadline:
            raise SidecarJobTimeout(f'sidecar 任务超过 {int(float(timeout))}s 未完成')
        await asyncio.sleep(step)
