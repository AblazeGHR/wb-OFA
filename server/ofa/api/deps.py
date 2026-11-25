"""FastAPI 依赖：运行时对象与管理端鉴权。"""
from __future__ import annotations

import hmac
import ipaddress

from fastapi import Depends, Request

from ..runtime import Runtime
from .errors import ApiError

LOOPBACK_NAMES = {'localhost'}


def get_runtime(request: Request) -> Runtime:
    runtime = getattr(request.app.state, 'runtime', None)
    if runtime is None:  # pragma: no cover - 只在装配错误时发生
        raise ApiError(500, 'internal_error', '服务尚未初始化')
    return runtime


def client_host(request: Request) -> str:
    client = request.client
    return '' if client is None else str(client.host or '')


def is_loopback(host: str) -> bool:
    value = (host or '').strip().lower()
    if not value:
        return False
    if value in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def require_admin(request: Request, runtime: Runtime = Depends(get_runtime)) -> None:
    """设置 OFA_ADMIN_TOKEN 时要求 Bearer；未设置时只接受 loopback。"""
    token = runtime.settings.admin_token
    if token:
        header = request.headers.get('authorization') or ''
        scheme, _, provided = header.partition(' ')
        if scheme.lower() != 'bearer' or not hmac.compare_digest(provided.strip(), token):
            raise ApiError(401, 'unauthorized', '管理员 token 无效或缺失')
        return
    if not is_loopback(client_host(request)):
        raise ApiError(401, 'unauthorized', '未配置 OFA_ADMIN_TOKEN 时仅接受本机访问')
