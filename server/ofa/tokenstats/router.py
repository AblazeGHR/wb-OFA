"""`/api/token-stats/*`：独立 router，提供 `install(app)`（不改 `main.py`）。

- 五个只读接口 + 一个刷新接口：`overview` / `daily` / `sessions` / `projects` /
  `status` / `refresh`；
- 读接口只读内存快照（首次访问会把 `data/tokenstats-cache.json` 读进内存，
  之后 <100ms）；缓存为空时**顺带**触发一次后台扫描，但本次请求立即返回；
- 刷新接口返回 `202 + jobId`，任务体是「扫描 + 重建快照」，进度/结果走现有
  `/api/jobs/{id}`；
- 与管理端其它路由同一套鉴权（`require_admin`：设置了 `OFA_ADMIN_TOKEN` 要 Bearer，
  否则只允许 loopback）。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from ..api.deps import require_admin
from ..config import Settings
from . import aggregate
from .service import TokenStatsService

log = logging.getLogger(__name__)

SERVICE_STATE_KEY = 'tokenstats'


def _service_for(request: Request) -> TokenStatsService:
    """优先用 `app.state.tokenstats`（测试/嵌入式注入），否则按运行时配置懒建。"""
    existing = getattr(request.app.state, SERVICE_STATE_KEY, None)
    if existing is not None:
        return existing
    runtime = getattr(request.app.state, 'runtime', None)
    settings = getattr(runtime, 'settings', None) or Settings.from_env()
    service = TokenStatsService.default(settings)
    setattr(request.app.state, SERVICE_STATE_KEY, service)
    return service


def build_router() -> APIRouter:
    router = APIRouter(
        prefix='/token-stats',
        tags=['token-stats'],
        dependencies=[Depends(require_admin)],
    )
    headers = {'Cache-Control': 'no-store'}

    @router.get('/overview')
    async def overview(
        request: Request,
        days: int = Query(default=aggregate.DEFAULT_DAYS, ge=aggregate.MIN_DAYS, le=aggregate.MAX_DAYS),
    ) -> JSONResponse:
        service = _service_for(request)
        await service.ensure_background_scan()
        payload = aggregate.build_overview(
            service.snapshot(), aggregate.clamp_days(days), source_status=service.source_status()
        )
        return JSONResponse(payload, headers=headers)

    @router.get('/daily')
    async def daily(
        request: Request,
        days: int = Query(default=aggregate.DEFAULT_DAYS, ge=aggregate.MIN_DAYS, le=aggregate.MAX_DAYS),
    ) -> JSONResponse:
        service = _service_for(request)
        await service.ensure_background_scan()
        payload = aggregate.build_daily(service.snapshot(), aggregate.clamp_days(days))
        return JSONResponse(payload, headers=headers)

    @router.get('/sessions')
    async def sessions(
        request: Request,
        limit: int = Query(default=20, ge=1, le=aggregate.MAX_LIMIT),
    ) -> JSONResponse:
        service = _service_for(request)
        await service.ensure_background_scan()
        payload = aggregate.build_sessions(service.snapshot(), aggregate.clamp_limit(limit, default=20))
        return JSONResponse(payload, headers=headers)

    @router.get('/projects')
    async def projects(
        request: Request,
        limit: int = Query(default=20, ge=1, le=aggregate.MAX_LIMIT),
    ) -> JSONResponse:
        service = _service_for(request)
        await service.ensure_background_scan()
        payload = aggregate.build_projects(service.snapshot(), aggregate.clamp_limit(limit, default=20))
        return JSONResponse(payload, headers=headers)

    @router.get('/status')
    async def status(request: Request) -> JSONResponse:
        service = _service_for(request)
        await service.ensure_background_scan()
        return JSONResponse(service.status(), headers=headers)

    @router.post('/refresh', status_code=202)
    async def refresh(request: Request) -> Any:
        service = _service_for(request)
        service.ensure_loaded()
        runtime = getattr(request.app.state, 'runtime', None)
        jobs = getattr(runtime, 'jobs', None) if runtime is not None else None
        if jobs is None:
            # 没有任务服务（极简嵌入场景）：后台跑，本次只回 202。
            service.start_background()
            return JSONResponse({'jobId': '', 'mode': 'background'}, status_code=202, headers=headers)

        async def runner(handle: Any) -> dict[str, Any]:
            handle.set_total(1)
            handle.set_progress(0, '扫描本地会话')
            report = await service.refresh()
            handle.set_progress(1, '完成')
            return report

        job_id, _created = jobs.submit(
            'tokenstats.scan', runner, dedupe_key='tokenstats', message='扫描本地会话'
        )
        return JSONResponse({'jobId': job_id}, status_code=202, headers=headers)

    return router


def install(app: Any, *, service: TokenStatsService | None = None) -> APIRouter:
    """把统计路由挂到 `/api` 下；`service` 仅测试/嵌入式注入用。"""
    if service is not None:
        setattr(app.state, SERVICE_STATE_KEY, service)
    router = build_router()
    app.include_router(router, prefix='/api')
    return router


__all__ = ['install', 'build_router', 'SERVICE_STATE_KEY']
