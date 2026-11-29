"""系统级设置：Windows 当前用户开机自启（HKCU Run）。

- 只暴露 `GET/PUT /api/system/autostart`；
- 非 Windows：GET 返回 `supported=false`，PUT 返回 422 `invalid_request`；
- 注册表/文件错误统一 500 `autostart_failed`（或服务给出的结构化码）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..models import AutostartRequest, AutostartStatus
from ..runtime import Runtime
from ..startup import AutostartError, AutostartService
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/system', tags=['system'])


def get_autostart_service(runtime: Runtime = Depends(get_runtime)) -> AutostartService:
    return AutostartService(runtime.settings)


@router.get('/autostart', response_model=AutostartStatus)
def get_autostart(
    service: AutostartService = Depends(get_autostart_service),
) -> dict[str, Any]:
    try:
        return service.status()
    except AutostartError as exc:
        raise ApiError(500, exc.code, exc.message) from None


@router.put('/autostart', response_model=AutostartStatus)
def put_autostart(
    payload: AutostartRequest,
    service: AutostartService = Depends(get_autostart_service),
) -> dict[str, Any]:
    if not service.supported:
        raise ApiError(422, 'invalid_request', '当前平台不支持开机自启（仅 Windows）')
    try:
        return service.enable() if payload.enabled else service.disable()
    except AutostartError as exc:
        raise ApiError(500, exc.code, exc.message) from None
