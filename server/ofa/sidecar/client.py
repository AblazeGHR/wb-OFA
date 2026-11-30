"""sidecar 内部 HTTP 客户端（默认 `127.0.0.1:7871`）。

契约：`docs/API_CONTRACT.md` §6（sidecar 内部契约，仅主服务调用）。

- 超时：连接 2s / 读取 30s（切号是阻塞动作，但 `/switch` 本身只排队，30s 足够）；
- 错误：sidecar 的统一错误体 `{"error":{"code","message","details"}}` 转成
  `SidecarError`，并把契约里的三个关键码映射成主服务的语义：
  `sidecar_unavailable`(503) / `switch_in_progress`(409) / `invalid_request`(422)；
- 安全：本模块**不记录任何请求体**；调用方负责保证 token 只在内存里。
"""
from __future__ import annotations

from typing import Any

import httpx

from ..config import Settings

# sidecar 业务码 → 主服务 HTTP 状态（主服务自己的错误体再统一包装）
_CODE_STATUS = {
    'switch_in_progress': 409,
    'session_copy_in_progress': 409,
    'session_sync_in_progress': 409,
    'client_running': 409,
    'invalid_request': 422,
    'not_supported': 501,
    'job_not_found': 404,
    'session_not_found': 404,
    'not_found': 404,
}

# 这些错误码原样透传给前端（便于 UI 给出针对性提示），其余统一折叠成 sidecar_error
_PASSTHROUGH_CODES = frozenset(
    {
        'switch_in_progress',
        'session_copy_in_progress',
        'session_sync_in_progress',
        'session_not_found',
        'invalid_request',
        'not_supported',
        'client_running',
        'client_not_installed',
        'client_state_error',
        'process_error',
        'io_error',
    }
)


class SidecarError(Exception):
    """结构化 sidecar 错误（已映射成主服务语义）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 502,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = int(status)
        self.details = details or {}

    def __repr__(self) -> str:  # pragma: no cover - 排障用
        return f'SidecarError(code={self.code!r}, status={self.http_status})'


def unavailable(message: str = 'sidecar 未运行或不可达') -> SidecarError:
    return SidecarError('sidecar_unavailable', message, status=503)


def _map_error(status: int, body: Any) -> SidecarError:
    payload = body if isinstance(body, dict) else {}
    error = payload.get('error') if isinstance(payload.get('error'), dict) else {}
    code = str(error.get('code') or '')
    message = str(error.get('message') or f'sidecar 返回 HTTP {status}')
    details = error.get('details') if isinstance(error.get('details'), dict) else {}

    if code in ('switch_in_progress', 'session_copy_in_progress', 'session_sync_in_progress'):
        return SidecarError(code, message, status=409, details=details)
    if code in _PASSTHROUGH_CODES:
        return SidecarError(code, message, status=_CODE_STATUS.get(code, 502), details=details)
    if status == 409:
        return SidecarError(code or 'switch_in_progress', message, status=409, details=details)
    if status == 404:
        return SidecarError(code or 'not_found', message, status=404, details=details)
    if status == 400:
        return SidecarError('invalid_request', message, status=422, details=details)
    if status >= 500:
        return SidecarError(code or 'sidecar_error', message, status=502, details=details)
    return SidecarError(code or 'sidecar_error', message, status=502, details=details)


def _job_id(body: Any, label: str) -> str:
    job_id = str((body or {}).get('jobId') or '') if isinstance(body, dict) else ''
    if not job_id:
        raise SidecarError('sidecar_error', f'sidecar 未返回{label}任务 id', status=502)
    return job_id


class SidecarClient:
    def __init__(
        self,
        settings: Settings,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.base_url = (base_url or settings.sidecar_base_url).rstrip('/')
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        # 只存在内存：自动拉起时由 Supervisor 注入，外部 sidecar 用 OFA_SIDECAR_TOKEN
        self._token: str | None = settings.sidecar_token

    # ── 生命周期 ─────────────────────────────────────────
    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            timeout = httpx.Timeout(
                self.settings.sidecar_read_timeout_sec,
                connect=self.settings.sidecar_connect_timeout_sec,
                write=self.settings.sidecar_connect_timeout_sec,
                pool=self.settings.sidecar_connect_timeout_sec,
            )
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=timeout,
                transport=self._transport,
                headers={'Accept': 'application/json'},
                # 本机 sidecar：绝不读 HTTP(S)_PROXY/ALL_PROXY。否则用户开了
                # SOCKS 代理但没装 socksio 时，构造客户端就会 ImportError，服务起不来。
                trust_env=False,
            )
        return self._client

    def set_token(self, token: str | None) -> None:
        self._token = (token or '').strip() or None

    def token_configured(self) -> bool:
        return bool(self._token)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ── 原子请求 ─────────────────────────────────────────
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        timeout: float | None = None,
    ) -> Any:
        headers = {'X-OFA-Sidecar-Token': self._token} if self._token else None
        try:
            response = await self.client.request(
                method, path, params=params, json=json, timeout=timeout, headers=headers
            )
        except httpx.TimeoutException:
            raise unavailable('sidecar 响应超时') from None
        except httpx.HTTPError:
            raise unavailable() from None

        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code >= 400:
            raise _map_error(response.status_code, body)
        if body is None:
            raise SidecarError('sidecar_error', 'sidecar 返回了非 JSON 响应', status=502)
        return body

    # ── 契约端点 ─────────────────────────────────────────
    async def health(self) -> dict[str, Any]:
        payload = await self._request('GET', '/health')
        return payload if isinstance(payload, dict) else {'ok': False}

    async def clients(self) -> dict[str, Any]:
        payload = await self._request('GET', '/clients')
        return payload if isinstance(payload, dict) else {}

    async def client_info(self, target: str) -> dict[str, Any]:
        """单端探测：返回单个 ClientInfo（同步 200，无缓存）。"""
        body = await self._request('GET', f'/clients/{target}')
        return body if isinstance(body, dict) else {}

    async def logout(self, payload: dict[str, Any]) -> dict[str, Any]:
        """让客户端退出登录（sidecar 同步返回 200 结果，不是 job）。"""
        body = await self._request('POST', '/logout', json=payload)
        return body if isinstance(body, dict) else {}

    async def start_switch(self, payload: dict[str, Any]) -> str:
        """提交切号，返回 sidecar 的 jobId。冲突由 `SidecarError(switch_in_progress)` 表达。"""
        body = await self._request('POST', '/switch', json=payload)
        return _job_id(body, '切号')

    async def job(self, job_id: str) -> dict[str, Any]:
        payload = await self._request('GET', f'/jobs/{job_id}')
        return payload if isinstance(payload, dict) else {}

    async def sessions(self, params: dict[str, Any]) -> dict[str, Any]:
        """枚举会话：`{sessions:[...], source:{...}, skipped?}`。"""
        payload = await self._request('GET', '/sessions', params=params)
        return payload if isinstance(payload, dict) else {'sessions': payload}

    async def session_detail(self, client: str, session_id: str, params: dict[str, Any]) -> dict[str, Any]:
        payload = await self._request('GET', f'/sessions/{client}/{session_id}', params=params)
        return payload if isinstance(payload, dict) else {'session': payload}

    async def copy_sessions(self, payload: dict[str, Any]) -> str:
        """提交会话复制（202 + jobId）；与切号共用一把闸门。"""
        body = await self._request('POST', '/sessions/copy', json=payload)
        return _job_id(body, '会话复制')

    async def sync_sessions(
        self,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """同步单个副本（同步返回 200 判定载荷，不是 job）。"""
        body = await self._request('POST', '/sessions/sync', json=payload, timeout=timeout)
        return body if isinstance(body, dict) else {}
