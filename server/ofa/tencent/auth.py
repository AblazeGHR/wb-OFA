"""腾讯登录协议客户端（扫码）：start / poll / profile。

所有上游调用共用一条 `httpx.AsyncClient`（连接 3s / 读取 10s 超时，契约性能预算）。
**绝不打印凭据**：错误信息只带 code 与 HTTP 状态，不带 URL query（含 state）与 token。
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from ..config import Settings
from . import realm

log = logging.getLogger(__name__)


class UpstreamError(RuntimeError):
    """上游错误：code 取契约错误码（upstream_timeout / upstream_error）。"""

    def __init__(self, code: str, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def envelope(response: httpx.Response) -> tuple[int, Any]:
    """腾讯统一信封 {code, msg, data}；HTTP 4xx 也可能是业务信封。"""
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应按 HTTP 状态处理
        return response.status_code, None
    if isinstance(payload, dict) and 'code' in payload:
        try:
            return int(payload.get('code', -1)), payload.get('data')
        except (TypeError, ValueError):
            return -1, payload.get('data')
    return response.status_code, payload


class AuthClient:
    """扫码登录上游客户端。测试可用 respx 拦截，或注入自定义 transport。"""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    # ── 生命周期 ─────────────────────────────────────────
    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            timeout = httpx.Timeout(
                self.settings.http_timeout_sec,
                connect=self.settings.http_connect_timeout_sec,
            )
            self._client = httpx.AsyncClient(
                timeout=timeout,
                transport=self._transport,
                follow_redirects=False,
                headers={'Accept-Encoding': 'gzip, deflate'},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ── 原子请求 ─────────────────────────────────────────
    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self.client.request(method, url, **kwargs)
        except httpx.TimeoutException:
            raise UpstreamError('upstream_timeout', '上游请求超时（>10s）') from None
        except httpx.HTTPError as exc:
            # 只报异常类型，不带 URL（含 state）与请求头
            raise UpstreamError('upstream_error', f'上游请求失败：{type(exc).__name__}') from None

    # ── 协议 ────────────────────────────────────────────
    async def start(self, variant: str) -> dict[str, str]:
        """申请扫码登录 state 与授权链接。"""
        url = f'{realm.chat_base(variant)}{realm.state_path(variant)}'
        response = await self.request(
            'POST',
            url,
            params={'platform': realm.realm_for(variant).platform},
            json={},
            headers=realm.headers(variant),
        )
        code, data = envelope(response)
        payload = data if isinstance(data, dict) else {}
        state = str(payload.get('state') or '')
        auth_url = str(payload.get('authUrl') or payload.get('auth_url') or payload.get('url') or '')
        if code != 0 or not state:
            raise UpstreamError('upstream_error', f'获取授权链接失败（code={code}）', status=response.status_code)
        log.info('登录 state 已申请 variant=%s', variant)
        return {'state': state, 'authUrl': auth_url}

    async def poll_token(self, variant: str, state: str) -> tuple[str, dict[str, Any]] | None:
        """轮询 token。返回 (accessToken, data)；尚未扫码/未确认返回 None。

        TODO(upstream): 上游没有「已扫码」这一状态，契约里的 `scanned` 目前不可得，
        因此 pending 会一直保持到 confirmed 或超时。
        """
        url = f'{realm.chat_base(variant)}{realm.token_path(variant)}'
        response = await self.request(
            'GET',
            url,
            params={'state': state},
            headers=realm.headers(variant),
        )
        code, data = envelope(response)
        payload = data if isinstance(data, dict) else {}
        access_token = str(payload.get('accessToken') or payload.get('access_token') or '')
        if code != 0 or not access_token:
            return None
        return access_token, payload

    async def fetch_profile(
        self,
        variant: str,
        state: str,
        access_token: str,
        domain: str = '',
    ) -> dict[str, Any]:
        """取账号信息（uid / nickname / enterpriseId / domain）。"""
        url = f'{realm.chat_base(variant)}{realm.account_path(variant)}'
        headers = realm.headers(variant, access_token)
        if domain:
            headers['X-Domain'] = domain
        response = await self.request('GET', url, params={'state': state}, headers=headers)
        code, data = envelope(response)
        payload = data if isinstance(data, dict) else {}
        if code != 0 or not payload.get('uid'):
            raise UpstreamError(
                'upstream_error',
                f'获取账号信息失败（code={code}）',
                status=response.status_code,
            )
        return payload
