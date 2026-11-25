"""统一错误体与异常处理：`{"error":{"code","message","details"}}`。"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..gateway.errors import GatewayError, anthropic_body, anthropic_type_for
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


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:  # noqa: ANN202
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(GatewayError)
    async def _gateway_error(request: Request, exc: GatewayError) -> JSONResponse:  # noqa: ANN202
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
