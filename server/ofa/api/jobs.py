"""任务查询端点：GET /api/jobs 与 GET /api/jobs/{id}。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ..models import Job, JobsResponse
from ..runtime import Runtime
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/jobs', tags=['jobs'])


@router.get('', response_model=JobsResponse)
def list_jobs(
    status: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=200),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    try:
        jobs = runtime.jobs.list(status=status, limit=limit)
    except ValueError as exc:
        raise ApiError(422, 'invalid_request', str(exc)) from None
    return {'jobs': jobs}


@router.get('/{job_id}', response_model=Job)
def get_job(job_id: str, runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    job = runtime.jobs.get(job_id)
    if job is None:
        raise ApiError(404, 'job_not_found', '任务不存在')
    return job
