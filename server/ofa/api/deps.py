"""FastAPI 依赖：运行时对象与管理端鉴权。"""
from __future__ import annotations

import hmac
import ipaddress
import logging

from fastapi import Depends, Request

from ..runtime import Runtime
from .errors import ApiError

LOOPBACK_NAMES = {'localhost'}

# 反向代理常见头。未配置 OFA_ADMIN_TOKEN 时出现任意一个就 401，
# 防止「本机反代把外部流量伪装成 127.0.0.1」绕过 loopback 信任。
PROXY_HEADERS = ('x-forwarded-for', 'x-real-ip', 'forwarded')
_proxy_warning_emitted = False

log = logging.getLogger(__name__)


def _reject_proxy_headers(request: Request, present: list[str]) -> None:
    global _proxy_warning_emitted
    if not _proxy_warning_emitted:
        _proxy_warning_emitted = True
        log.warning(
            '检测到反向代理头（%s）但未配置 OFA_ADMIN_TOKEN；已按 401 拒绝（仅首次提示）',
            ', '.join(present),
        )
    raise ApiError(
        401,
        'proxy_requires_admin_token',
        '检测到反向代理头但未配置 OFA_ADMIN_TOKEN，请配置后使用 Bearer 访问',
    )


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
    """设置 OFA_ADMIN_TOKEN 时要求 Bearer；未设置时只接受 loopback。

    反代防线：未设管理员 token 时，只要请求带 `X-Forwarded-For` / `X-Real-IP` /
    `Forwarded` 就一律 401——说明前面有代理，loopback 信任不再成立。
    """
    token = runtime.settings.admin_token
    if token:
        header = request.headers.get('authorization') or ''
        scheme, _, provided = header.partition(' ')
        if scheme.lower() != 'bearer' or not hmac.compare_digest(provided.strip(), token):
            raise ApiError(401, 'unauthorized', '管理员 token 无效或缺失')
        return
    present = [name for name in PROXY_HEADERS if request.headers.get(name)]
    if present:
        _reject_proxy_headers(request, present)
    if not is_loopback(client_host(request)):
        raise ApiError(401, 'unauthorized', '未配置 OFA_ADMIN_TOKEN 时仅接受本机访问')
