"""HTTP 安全中间件：请求体上限 + 安全响应头。

- **请求体上限**：`/api/*` 1MB、`/v1/*` 32MB（可配）。有 `Content-Length` 时直接判，
  没有时包 `receive` 累加计数——chunked 请求同样生效；响应（含 SSE）不受影响。
- **安全响应头**：HTML 加 CSP / nosniff / Referrer-Policy；其余响应只加 nosniff。
  只改响应头，不改静态文件内容。
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from starlette.exceptions import HTTPException

from .api.errors import error_response

log = logging.getLogger(__name__)

CSP_POLICY = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; connect-src 'self'"
)

Message = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


def _path_limit(path: str, api_limit: int, gateway_limit: int) -> int | None:
    if path == '/v1' or path.startswith('/v1/'):
        return gateway_limit
    if path == '/api' or path.startswith('/api/'):
        return api_limit
    return None


def _too_large(limit: int, path: str):
    return error_response(
        413,
        'request_too_large',
        f'请求体超过上限（{limit} 字节）',
        {'limitBytes': limit},
        path=path,
    )


class BodyLimitMiddleware:
    """纯 ASGI 中间件：超限直接 413，不把大包读进内存。"""

    def __init__(self, app: Any, *, api_limit: int, gateway_limit: int) -> None:
        self.app = app
        self.api_limit = int(api_limit)
        self.gateway_limit = int(gateway_limit)

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return
        path = str(scope.get('path') or '')
        limit = _path_limit(path, self.api_limit, self.gateway_limit)
        if not limit or limit <= 0:
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode('latin-1').lower(): value.decode('latin-1')
            for key, value in scope.get('headers') or []
        }
        declared = headers.get('content-length')
        if declared is not None:
            try:
                declared_bytes = int(declared)
            except ValueError:
                declared_bytes = None
            if declared_bytes is not None and declared_bytes > limit:
                await self._reject(scope, receive, send, limit)
                return

        total = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal total
            message = await receive()
            if message.get('type') == 'http.request':
                total += len(message.get('body') or b'')
                if total > limit:
                    # 用 HTTPException：FastAPI 的 body 解析会原样 re-raise，
                    # 再由统一错误处理器输出 413（自定义异常会被裹成 400）。
                    raise HTTPException(
                        status_code=413, detail=f'请求体超过上限（{limit} 字节）'
                    )
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message.get('type') == 'http.response.start':
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except HTTPException as exc:
            if exc.status_code == 413 and not response_started:
                await self._reject(scope, receive, send, limit)
            else:
                raise
            # 响应已开始（理论上请求体读完后才会开始）：只能中断连接，交给服务器关闭

    async def _reject(self, scope: Message, receive: Receive, send: Send, limit: int) -> None:
        log.warning('请求体超过上限 path=%s limit=%s', scope.get('path'), limit)
        await _too_large(limit, str(scope.get('path') or ''))(scope, receive, send)


class StaticCacheMiddleware:
    """静态资源缓存策略。

    - `/assets/*` 是内容哈希文件名 → 一年 immutable；
    - 其余 HTML（含 SPA 深链回退）→ `no-store`，避免浏览器缓存旧 index.html
      引用已被重新构建删除的 chunk（实测会 404 并导致整页白屏）。
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return
        path = str(scope.get('path') or '')

        async def send_with_cache(message: Message) -> None:
            if message.get('type') == 'http.response.start':
                headers = list(message.get('headers') or [])
                ctype = next(
                    (value for key, value in headers if key.lower() == b'content-type'), b''
                )
                if path.startswith('/assets/'):
                    headers.append((b'cache-control', b'public, max-age=31536000, immutable'))
                elif ctype.startswith(b'text/html'):
                    headers.append((b'cache-control', b'no-store, must-revalidate'))
                message = {**message, 'headers': headers}
            await send(message)

        await self.app(scope, receive, send_with_cache)


class SecurityHeadersMiddleware:
    """给响应追加安全头（HTML 加 CSP；所有响应加 nosniff）。"""
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message.get('type') == 'http.response.start':
                headers = list(message.get('headers') or [])
                lower = {key.lower() for key, _value in headers}
                content_type = ''
                for key, value in headers:
                    if key.lower() == b'content-type':
                        content_type = value.decode('latin-1').lower()
                        break
                additions: list[tuple[bytes, bytes]] = []
                if b'x-content-type-options' not in lower:
                    additions.append((b'x-content-type-options', b'nosniff'))
                if content_type.startswith('text/html'):
                    if b'content-security-policy' not in lower:
                        additions.append((b'content-security-policy', CSP_POLICY.encode('latin-1')))
                    if b'referrer-policy' not in lower:
                        additions.append((b'referrer-policy', b'no-referrer'))
                if additions:
                    message = {**message, 'headers': headers + additions}
            await send(message)

        await self.app(scope, receive, send_with_headers)
