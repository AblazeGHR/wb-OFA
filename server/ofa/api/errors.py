"""统一错误体与异常处理：`{"error":{"code","message","details"}}`。

另外承担一件「收尾记账」：`/v1` 的**前置拒绝**（密钥鉴权、IP/模型白名单、配额）
发生在 `gateway/relay.py` 之前，relay 不会为它们写 `request_logs`；这里补一条最小
流水，让管理端的日志页与错误率能看见「被拒绝的请求」。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..gateway.errors import GatewayError, anthropic_body, anthropic_type_for, quota_exhausted
from ..gateway.logstore import RequestLogEntry
from ..security.redact import scrub

log = logging.getLogger(__name__)

# HTTP 状态 → 默认错误码（契约错误码表）
STATUS_CODES = {
    400: 'invalid_request',
    401: 'unauthorized',
    403: 'unauthorized',
    404: 'not_found',
    405: 'invalid_request',
    409: 'conflict',
    413: 'request_too_large',
    422: 'invalid_request',
    500: 'internal_error',
    501: 'not_supported',
    502: 'upstream_error',
    504: 'upstream_timeout',
}


class ApiError(Exception):
    """业务错误：直接映射成契约错误体。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        self.details = details or {}


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {'error': {'code': code, 'message': scrub(message), 'details': details or {}}}


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    *,
    path: str = '',
) -> JSONResponse:
    """统一错误响应。

    `/v1/*` 是兼容端点，错误体必须是**协议原生**形状（docs/API_CONTRACT.md §4）：

    - `/v1/messages*`（Anthropic）→ `{"type":"error","error":{"type","message"}}`；
    - 其余 `/v1/*`（OpenAI）→ `{"error":{"message","type","param","code"}}`；
    - 管理端 `/api/*` 继续用契约信封。
    """
    if path.startswith('/v1/messages'):
        return JSONResponse(
            status_code=status_code,
            content=anthropic_body(
                scrub(message), status_code=status_code, type=anthropic_type_for(status_code)
            ),
        )
    if path.startswith('/v1'):
        return JSONResponse(
            status_code=status_code,
            content={
                'error': {
                    'message': scrub(message),
                    'type': _openai_type(status_code),
                    'param': None,
                    'code': code,
                }
            },
        )
    return JSONResponse(status_code=status_code, content=error_body(code, message, details))


def _openai_type(status_code: int) -> str:
    if status_code == 401:
        return 'invalid_request_error'
    if status_code == 403:
        return 'permission_error'
    if status_code == 429:
        return 'rate_limit_error'
    if status_code >= 500:
        return 'api_error'
    return 'invalid_request_error'


# ── /v1 前置拒绝补记（鉴权 / 白名单 / 配额）────────────────
#: 生成类端点 → protocol（长前缀在前：`/v1/messages/count_tokens` 归 messages）。
#: `/v1/models` 之类不记：它不是生成请求，记了只会污染日志与用量统计。
_V1_PROTOCOLS: tuple[tuple[str, str], ...] = (
    ('/v1/messages/count_tokens', 'messages'),
    ('/v1/messages', 'messages'),
    ('/v1/responses', 'responses'),
    ('/v1/chat/completions', 'chat'),
)

#: 前置拒绝白名单：status → 允许的 code。
#: `variant_not_allowed` 是 `relay.open()` 里抛的（此时 relay 已经记账），刻意不列；
#: relay 记账的 502/503/404/504 与上游 429 同样不在表里，因此一笔请求不会写两行。
_PREFLIGHT_CODES: dict[int, frozenset[str]] = {
    401: frozenset({'invalid_api_key'}),
    403: frozenset({'model_not_allowed', 'ip_not_allowed'}),
    429: frozenset({'insufficient_quota'}),
}

#: 「密钥配额耗尽」的规范文案：429 里只有它发生在 relay 之前（账号积分耗尽与它
#: 同 status 同 code，但已由 relay 记账）。`GatewayError` 没有 `logged` 标记，
#: 只能按工厂产物的 message 区分；文案若调整，两边同源、这里自动跟随。
_KEY_QUOTA_MESSAGE = quota_exhausted().message


def _protocol_for_path(path: str) -> str:
    for prefix, protocol in _V1_PROTOCOLS:
        if path == prefix or path.startswith(prefix + '/'):
            return protocol
    return ''


def _client_host(request: Request) -> str:
    client = request.client
    return '' if client is None else str(client.host or '')


def _is_preflight_rejection(exc: GatewayError) -> bool:
    allowed = _PREFLIGHT_CODES.get(exc.status_code)
    if not allowed or exc.code not in allowed:
        return False
    if exc.status_code == 429:
        return exc.message == _KEY_QUOTA_MESSAGE
    return True


def _log_preflight_rejection(request: Request, exc: GatewayError) -> None:
    """把 `/v1` 的前置拒绝补进 `request_logs` 与 `usage_*`（失败不影响响应）。

    只写元数据：`protocol` 由路径推导，`model` 空、`key_id`/`account_id` 空、
    tokens/credit 为 0、`error_code` 用协议错误码；**不读请求体、不碰 header、
    不记 prompt**。`RequestLogStore.record` 自身已吞异常，这里再兜一层以防
    runtime 装配不全。
    """
    if not _is_preflight_rejection(exc):
        return
    path = request.url.path
    if not path.startswith('/v1/'):
        return
    protocol = _protocol_for_path(path)
    if not protocol:
        return
    runtime = getattr(request.app.state, 'runtime', None)
    if runtime is None:  # pragma: no cover - 只在装配错误时发生
        return
    try:
        runtime.gateway.logs.record(
            RequestLogEntry(
                protocol=protocol,
                model='',
                status_code=exc.status_code,
                key_id=None,
                account_id=None,
                prompt_tokens=0,
                completion_tokens=0,
                credit=0,
                client_ip=_client_host(request),
                error_code=exc.code or '',
            )
        )
    except Exception as error:  # noqa: BLE001 - 记账失败不能改变响应
        log.warning(
            '前置拒绝记账失败 protocol=%s status=%s err=%s',
            protocol,
            exc.status_code,
            type(error).__name__,
        )


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:  # noqa: ANN202
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(GatewayError)
    async def _gateway_error(request: Request, exc: GatewayError) -> JSONResponse:  # noqa: ANN202
        # 鉴权/白名单/配额这类前置拒绝没经过 relay，先补一条流水（写失败不影响响应）。
        _log_preflight_rejection(request, exc)
        # `/v1/*` 的错误体是协议原生格式（契约要求），不走管理端信封。
        if request.url.path.startswith('/v1/messages'):
            return JSONResponse(
                status_code=exc.status_code, content=exc.anthropic_body(), headers=exc.headers or None
            )
        return JSONResponse(status_code=exc.status_code, content=exc.body(), headers=exc.headers or None)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:  # noqa: ANN202
        details = {'errors': [{'loc': list(item.get('loc', ())), 'msg': scrub(item.get('msg', ''))} for item in exc.errors()]}
        return error_response(422, 'invalid_request', '请求参数非法', details, path=request.url.path)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:  # noqa: ANN202
        code = STATUS_CODES.get(exc.status_code, 'internal_error')
        message = exc.detail if isinstance(exc.detail, str) else code
        return error_response(exc.status_code, code, message, path=request.url.path)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:  # noqa: ANN202
        log.exception('未处理异常：%s', type(exc).__name__)
        return error_response(
            500, 'internal_error', f'内部错误：{type(exc).__name__}', path=request.url.path
        )
