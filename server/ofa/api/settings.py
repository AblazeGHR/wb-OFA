"""GET/PUT /api/settings：只暴露调度与积分两组键，非法值 422。

- GET 返回当前生效值（含默认值合并后的完整快照）；
- PUT 支持部分更新（只给要改的字段即可），落 `settings` 表后**立即生效**：
  调度器重排下一次时刻、积分缓存 TTL / stale 阈值即时切换。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from ..models import AppSettings
from ..runtime import Runtime
from ..settings_store import SettingsValidationError
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/settings', tags=['settings'])


@router.get('', response_model=AppSettings)
def get_settings(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    return runtime.settings_store.snapshot()


@router.put('', response_model=AppSettings)
def put_settings(
    payload: dict[str, Any] = Body(default_factory=dict),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    try:
        return runtime.settings_store.update(payload)
    except SettingsValidationError as exc:
        raise ApiError(422, 'invalid_request', exc.message, exc.details) from None
