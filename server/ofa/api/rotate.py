"""自动轮换 API：手动触发 + 状态查询。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..models import JobAccepted, RotateStatus
from ..runtime import Runtime
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/rotate', tags=['rotate'])


@router.post('/run-now', response_model=JobAccepted)
async def run_now(runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    """立即执行一次轮换（不看 enabled；enabled 只约束定时循环）。"""
    job_id, created = runtime.tasks.submit_rotate('api')
    if job_id is None:  # pragma: no cover - 轮换任务总会建 job
        raise ApiError(409, 'rotate_unavailable', '轮换服务不可用')
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})


@router.get('/status', response_model=RotateStatus)
def status(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    return runtime.rotate.status(next_run_at=runtime.scheduler.next_rotate_at())
