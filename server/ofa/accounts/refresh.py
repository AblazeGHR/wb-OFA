"""账号层续期：判断阈值 → 调上游 → **原子**写回；失败只标 `need_relogin`。

不变量：
- 刷新失败**不删账号、不清凭据**，只把 `status` 改成 `need_relogin`（让 UI 显示
  「需重新扫码」），避免一次网络抖动丢掉可用账号；
- 刷新成功在一个事务里同时更新 `account_secrets.cipher` 与 `token_expires_at`；
- 日志与返回值都不含 token / 完整 uid。
"""
from __future__ import annotations

import logging
from typing import Any

from ..config import Settings
from ..tencent.refresh import RefreshClient, RefreshResult, needs_refresh
from .store import AccountStore

log = logging.getLogger(__name__)

STATUS_NEED_RELOGIN = 'need_relogin'
STATUS_ACTIVE = 'active'


class TokenRefresher:
    def __init__(
        self,
        store: AccountStore,
        settings: Settings,
        client: RefreshClient | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.client = client or RefreshClient(settings)

    async def ensure_fresh(self, account_id: str, *, force: bool = False) -> dict[str, Any]:
        """到期不足 3 天（或 `force`）时刷新。返回结构化结果，不抛异常。"""
        row = self.store.get_row(account_id)
        if row is None:
            return {
                'accountId': account_id,
                'ok': False,
                'refreshed': False,
                'reason': 'account_not_found',
                'message': '账号不存在',
            }
        expires_at = row['token_expires_at']
        if not force and not needs_refresh(expires_at):
            return {
                'accountId': account_id,
                'ok': True,
                'refreshed': False,
                'reason': 'not_due',
                'expiresAt': expires_at,
                'message': '',
            }

        try:
            secrets = self.store.get_secrets(account_id) or {}
        except Exception as exc:  # noqa: BLE001 - 解密失败按需重新登录处理，不崩任务
            message = f'凭据解密失败：{type(exc).__name__}'
            self._mark_need_relogin(account_id, message)
            return {
                'accountId': account_id,
                'ok': False,
                'refreshed': False,
                'reason': 'secrets_unavailable',
                'message': message,
            }

        if not str(secrets.get('refresh_token') or ''):
            message = '账号缺少 refreshToken，需要重新扫码登录'
            self._mark_need_relogin(account_id, message)
            return {
                'accountId': account_id,
                'ok': False,
                'refreshed': False,
                'reason': 'missing_refresh_token',
                'message': message,
            }

        result: RefreshResult = await self.client.refresh(row['variant'], secrets)
        if not result.ok:
            # 失败不删账号：只标记需重新登录，凭据原样保留（可能只是网络抖动）
            self._mark_need_relogin(account_id, result.message)
            log.info('token 续期失败 account=%s reason=%s', account_id, result.message)
            return {
                'accountId': account_id,
                'ok': False,
                'refreshed': False,
                'reason': 'refresh_failed',
                'message': result.message,
                'expiresAt': expires_at,
            }

        merged = dict(secrets)
        merged['access_token'] = result.access_token
        if result.refresh_token:
            merged['refresh_token'] = result.refresh_token
        if result.expires_at:
            merged['expires_at'] = result.expires_at
        if result.domain:
            merged['domain'] = result.domain

        self.store.apply_refresh(
            account_id,
            secrets=merged,
            token_expires_at=result.expires_at or expires_at,
            status=STATUS_ACTIVE,
        )
        self.store.add_checkin_log(account_id, 'keepalive', 'ok', 'token 已续期')
        log.info('token 续期成功 account=%s expires_at=%s', account_id, result.expires_at)
        return {
            'accountId': account_id,
            'ok': True,
            'refreshed': True,
            'reason': 'refreshed',
            'expiresAt': result.expires_at or expires_at,
            'message': result.message,
        }

    def _mark_need_relogin(self, account_id: str, message: str) -> None:
        self.store.set_status(account_id, STATUS_NEED_RELOGIN)
        self.store.add_checkin_log(account_id, 'keepalive', 'failed', message)
