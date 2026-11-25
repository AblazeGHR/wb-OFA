"""签到/活跃任务端点与留痕查询。

- `POST /api/accounts/{id}/checkin` → 202 + jobId（同账号已有任务时 200 复用）
- `POST /api/accounts/checkin` → 202 + jobId（全账号，total=账号数）
- `GET  /api/checkin/logs?accountId=&limit=` → 最近的 checkin_logs
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ..models import CheckinLogsResponse, JobAccepted
from ..runtime import Runtime
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(tags=['checkin'])

# 注意：`/accounts/checkin` 与 `/accounts/{account_id}/checkin` 段数不同，不会互相吞掉。


@router.post('/accounts/checkin', response_model=JobAccepted)
async def checkin_all(runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    job_id, created = runtime.tasks.submit_checkin(None)
    if job_id is None:  # pragma: no cover - 全账号任务总会建 job（哪怕 0 个账号）
        raise ApiError(409, 'account_busy', '无法提交签到任务')
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})


@router.get('/checkin/logs', response_model=CheckinLogsResponse)
def checkin_logs(
    accountId: str | None = Query(default=None),  # noqa: N803 - 契约字段名
    limit: int = Query(default=50, ge=1, le=500),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {'logs': runtime.store.list_checkin_logs(accountId, limit)}


@router.post('/accounts/{account_id}/checkin', response_model=JobAccepted)
async def checkin_one(account_id: str, runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    if runtime.store.get_row(account_id) is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    job_id, created = runtime.tasks.submit_checkin(account_id)
    if job_id is None:  # pragma: no cover - 上面已判存在
        raise ApiError(404, 'account_not_found', '账号不存在')
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})
