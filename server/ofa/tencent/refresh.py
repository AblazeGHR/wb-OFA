"""Token 续期协议（`POST /v2/plugin/auth/token/refresh`）。

协议要点（对齐参考实现 workbuddy-manager `tencent.refresh_token` 与
wb-switch-core `refresh.rs`）：

- `refreshToken` 走 **`X-Refresh-Token` 头**，不是 body；
- 必须带 `X-Auth-Refresh-Source: plugin`，缺了会被网关判成另一种客户端来源
  （国际版实测 `12153 invalid_grant`）；
- 响应可能是 `{accessToken,...}` 或 `{code,data:{accessToken,...}}` 两种形态；
- `expiresIn` 是相对秒数；缺省时**保留旧到期时间**，不臆测。

本模块只做协议与阈值判断；「刷新后原子写库 / 失败标 need_relogin」在
`ofa.accounts.refresh` 里做（那里才有 store）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..config import Settings
from ..ids import iso_after, iso_from_epoch, now_iso, parse_iso
from . import realm
from .auth import AuthClient, UpstreamError, envelope

log = logging.getLogger(__name__)

REFRESH_PATH = '/v2/plugin/auth/token/refresh'

# 剩余寿命低于该值即续期。3 天：巡检粒度（每天若干次）远小于它，
# 又不会在签发后立刻白刷。
REFRESH_SKEW_SEC = 3 * 86400

# 上游对 expiresIn 的合理上限（10 年）；越界值不采信。
_MAX_EXPIRES_IN = 10 * 365 * 86400


def needs_refresh(
    token_expires_at: str | None,
    *,
    now: datetime | None = None,
    skew_sec: int = REFRESH_SKEW_SEC,
) -> bool:
    """该账号是否进入续期窗口。到期时间缺失视为「需要」（有 refresh token 才刷）。"""
    if not token_expires_at:
        return True
    parsed = parse_iso(token_expires_at)
    if parsed is None:
        return True
    moment = now or datetime.now().astimezone()
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return (parsed - moment).total_seconds() <= skew_sec


@dataclass(frozen=True, slots=True)
class RefreshResult:
    ok: bool
    message: str
    access_token: str = ''
    refresh_token: str = ''
    expires_at: str | None = None
    domain: str = ''

    def public(self) -> dict[str, Any]:
        """对外/落日志的形态：**不含任何 token**。"""
        return {'ok': self.ok, 'message': self.message, 'expiresAt': self.expires_at}


def _expires_at(body: dict[str, Any], previous: str | None) -> str | None:
    raw = body.get('expiresAt')
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        seconds = float(raw) / 1000.0 if float(raw) > 1e11 else float(raw)
        return iso_from_epoch(seconds)
    if isinstance(raw, str) and raw.strip():
        parsed = parse_iso(raw)
        if parsed is not None:
            return parsed.isoformat(timespec='seconds')
    expires_in = body.get('expiresIn')
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool):
        if 0 < expires_in < _MAX_EXPIRES_IN:
            return iso_after(float(expires_in))
    return previous


class RefreshClient:
    def __init__(self, settings: Settings, auth: AuthClient | None = None) -> None:
        self.settings = settings
        self._auth = auth

    @property
    def auth(self) -> AuthClient:
        if self._auth is None:
            self._auth = AuthClient(self.settings)
        return self._auth

    def _headers(self, variant: str, secrets: dict[str, Any]) -> dict[str, str]:
        access_token = str(secrets.get('access_token') or '')
        uid = str(secrets.get('uid') or '')
        enterprise_id = str(secrets.get('enterprise_id') or secrets.get('enterpriseId') or '')
        headers = realm.headers(variant, access_token or None, uid or None)
        headers['X-Refresh-Token'] = str(secrets.get('refresh_token') or '')
        headers['X-Auth-Refresh-Source'] = 'plugin'
        if uid:
            headers['X-User-Id'] = uid
        if enterprise_id:
            headers['X-Enterprise-Id'] = enterprise_id
            headers['X-Tenant-Id'] = enterprise_id
        device_token = str(secrets.get('device_token') or '')
        if device_token:
            headers['X-Device-Token'] = device_token
        return headers

    async def refresh(self, variant: str, secrets: dict[str, Any]) -> RefreshResult:
        refresh_token = str(secrets.get('refresh_token') or '').strip()
        if not refresh_token:
            return RefreshResult(False, '账号缺少 refreshToken，只能重新扫码登录')
        url = f'{realm.chat_base(variant)}{REFRESH_PATH}'
        try:
            response = await self.auth.request(
                'POST', url, json={}, headers=self._headers(variant, secrets)
            )
        except UpstreamError as exc:
            return RefreshResult(False, exc.message)

        if response.status_code >= 400:
            # 不把响应体塞进消息：失败体里可能带旧 token 片段
            return RefreshResult(False, f'刷新失败（HTTP {response.status_code}），登录态可能已失效')

        code, data = envelope(response)
        body = data if isinstance(data, dict) else {}
        if not body.get('accessToken') and isinstance(data, dict) and isinstance(data.get('data'), dict):
            body = data['data']
        if code not in (0, 200) and not body.get('accessToken'):
            return RefreshResult(False, f'刷新失败（code={code}）')

        access_token = str(body.get('accessToken') or body.get('access_token') or '')
        if not access_token:
            return RefreshResult(False, '刷新响应缺少 accessToken，需重新扫码登录')
        new_refresh = str(body.get('refreshToken') or body.get('refresh_token') or '')
        expires_at = _expires_at(body, str(secrets.get('expires_at') or '') or None)
        domain = str(body.get('domain') or secrets.get('domain') or '')
        log.info('token 已续期 variant=%s expires_at=%s', variant, expires_at or now_iso())
        return RefreshResult(
            True,
            '刷新成功',
            access_token=access_token,
            refresh_token=new_refresh,
            expires_at=expires_at,
            domain=domain,
        )
