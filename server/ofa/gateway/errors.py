"""OpenAI 原生错误体：`{"error": {"message", "type", "param", "code"}}`。

`/v1/*` 与 `/api/*` 的错误格式**刻意不同**（docs/API_CONTRACT.md 第 4 节：
「错误体保持协议原生格式」）。OpenAI SDK / Claude Code / Codex 这些客户端按
`error.message` + `error.code` 分支，套用管理端的 `{error:{code,message,details}}`
会让它们把 401 当成未知错误反复重试。

错误分类到 OpenAI 语义的映射（与参考实现 workbuddy-manager 的 `_oai_error` 同口径）：

| 上游分类 | HTTP | type | code |
|---|---|---|---|
| 密钥缺失/错误 | 401 | invalid_request_error | invalid_api_key |
| model 不在白名单 | 403 | permission_error | model_not_allowed |
| variant 不允许 | 403 | permission_error | variant_not_allowed |
| IP 不允许 | 403 | permission_error | ip_not_allowed |
| token 配额耗尽 | 429 | insufficient_quota | insufficient_quota |
| 上游软限流 | 429 | rate_limit_error | rate_limit_exceeded |
| 账号积分耗尽 | 429 | insufficient_quota | insufficient_quota |
| 无可用账号 | 503 | service_unavailable | no_account_available |
| 上游 5xx / 传输失败 | 502 | api_error | upstream_error |
| 上游超时 | 504 | api_error | upstream_timeout |
| 请求体非法 | 400 | invalid_request_error | invalid_request |
"""
from __future__ import annotations

from typing import Any, Mapping

ERROR_TYPES = {
    'invalid_request_error',
    'authentication_error',
    'permission_error',
    'rate_limit_error',
    'insufficient_quota',
    'api_error',
    'service_unavailable',
    'content_filter',
}

#: Anthropic 的错误类型是另一套枚举（SDK 按 `error.type` 分支）。
ANTHROPIC_ERROR_TYPES = {
    'invalid_request_error',
    'authentication_error',
    'permission_error',
    'not_found_error',
    'request_too_large',
    'rate_limit_error',
    'api_error',
    'overloaded_error',
}


def anthropic_type_for(status_code: int) -> str:
    """HTTP 状态 → Anthropic 错误类型。"""
    if status_code == 401:
        return 'authentication_error'
    if status_code == 403:
        return 'permission_error'
    if status_code == 404:
        return 'not_found_error'
    if status_code == 413:
        return 'request_too_large'
    if status_code == 429:
        return 'rate_limit_error'
    if status_code == 503 or status_code == 529:
        return 'overloaded_error'
    if status_code >= 500:
        return 'api_error'
    return 'invalid_request_error'


def anthropic_body(message: str, *, status_code: int = 400, type: str | None = None) -> dict[str, Any]:  # noqa: A002
    """Anthropic 原生错误体：`{"type":"error","error":{"type","message"}}`。"""
    kind = type if type in ANTHROPIC_ERROR_TYPES else anthropic_type_for(status_code)
    return {'type': 'error', 'error': {'type': kind, 'message': message}}


class GatewayError(Exception):
    """网关错误：直接被异常处理器渲染成 OpenAI 错误体。"""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        type: str = 'invalid_request_error',  # noqa: A002 - 与 OpenAI 字段同名
        code: str | None = None,
        param: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.message = message
        self.type = type if type in ERROR_TYPES else 'invalid_request_error'
        self.code = code
        self.param = param
        self.headers = dict(headers or {})

    def body(self) -> dict[str, Any]:
        return {
            'error': {
                'message': self.message,
                'type': self.type,
                'param': self.param,
                'code': self.code,
            }
        }

    def anthropic_body(self) -> dict[str, Any]:
        """Anthropic 协议的错误体（`/v1/messages` 用）。"""
        return anthropic_body(self.message, status_code=self.status_code)

    def __repr__(self) -> str:  # 不带 message 之外的任何上下文，避免误带凭据
        return f'GatewayError(status={self.status_code}, code={self.code!r})'


# ── 常用错误工厂 ─────────────────────────────────────────
def invalid_api_key(message: str = 'Incorrect API key provided.') -> GatewayError:
    return GatewayError(401, message, code='invalid_api_key')


def invalid_request(message: str, *, param: str | None = None) -> GatewayError:
    return GatewayError(400, message, code='invalid_request', param=param)


def model_not_allowed(model: str) -> GatewayError:
    return GatewayError(
        403,
        f'API key is not allowed to use model {model!r}.',
        type='permission_error',
        code='model_not_allowed',
        param='model',
    )


def variant_not_allowed(variant: str) -> GatewayError:
    return GatewayError(
        403,
        f'API key is restricted to the {variant!r} realm; no routable account in this realm.',
        type='permission_error',
        code='variant_not_allowed',
    )


def ip_not_allowed(ip: str) -> GatewayError:
    return GatewayError(
        403,
        f'Requests from IP {ip} are not allowed for this API key.',
        type='permission_error',
        code='ip_not_allowed',
    )


def quota_exhausted() -> GatewayError:
    return GatewayError(
        429,
        'You exceeded your current token quota; check the key limits in OFA.',
        type='insufficient_quota',
        code='insufficient_quota',
    )


def rate_limited(message: str = 'Upstream is rate limiting requests; retry later.', retry_after: float | None = None) -> GatewayError:
    headers = {'Retry-After': str(int(max(1.0, retry_after)))} if retry_after else None
    return GatewayError(429, message, type='rate_limit_error', code='rate_limit_exceeded', headers=headers)


def no_account_available(detail: str = '') -> GatewayError:
    message = 'No healthy account available in the pool; check /api/accounts or retry later.'
    if detail:
        message = f'{message} ({detail})'
    return GatewayError(503, message, type='service_unavailable', code='no_account_available')


def upstream_error(message: str, *, status_code: int = 502) -> GatewayError:
    return GatewayError(status_code, message, type='api_error', code='upstream_error')


def upstream_timeout() -> GatewayError:
    return GatewayError(504, 'Upstream request timed out.', type='api_error', code='upstream_timeout')
