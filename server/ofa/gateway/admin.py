"""`GET/PUT /api/gateway/settings`：网关运营配置（只两把键）。

- 只读写 `gateway.modelAliases` 与 `gateway.logRetentionDays`；
- 与 backend 的 `/api/settings`（`scheduler.*` / `credits.*`）**互不影响**：
  那边有调度器热更新订阅，这里只是两个纯数据键，所以单独一个模块、单独一张路由；
- 校验失败 → 422 `invalid_request`（契约错误体，带 `details.field`）；
- 变更写一条审计（只记条数与天数，不记别名映射本身）。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, Request

from ..api.deps import get_runtime
from ..api.errors import ApiError
from ..runtime import Runtime
from .settings_store import (
    MAX_ALIASES,
    RETENTION_MAX_DAYS,
    RETENTION_MIN_DAYS,
    GatewaySettings,
    GatewaySettingsError,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix='/gateway', tags=['gateway-admin'])


def _payload(settings: GatewaySettings) -> dict[str, Any]:
    body = settings.as_dict()
    body['limits'] = {
        'maxAliases': MAX_ALIASES,
        'logRetentionDays': {'min': RETENTION_MIN_DAYS, 'max': RETENTION_MAX_DAYS},
    }
    return body


@router.get('/settings')
def get_gateway_settings(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    return _payload(runtime.gateway.prefs.load())


@router.put('/settings')
def update_gateway_settings(
    request: Request,
    patch: dict[str, Any] = Body(default_factory=dict),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    try:
        settings = runtime.gateway.prefs.update(patch)
    except GatewaySettingsError as exc:
        # 走 /api 契约错误体（gateway.errors 是 /v1 原生形状，不适用管理端）。
        raise ApiError(422, 'invalid_request', exc.message, exc.details) from None
    client = request.client
    try:
        runtime.store.audit(
            'gateway.settings.update',
            detail={
                'aliasCount': len(settings.model_aliases),
                'logRetentionDays': settings.log_retention_days,
            },
            ip='' if client is None else str(client.host or ''),
        )
    except Exception:  # noqa: BLE001 - 审计失败不影响配置生效
        log.warning('网关设置审计写入失败')
    return _payload(settings)


__all__ = ['router']
