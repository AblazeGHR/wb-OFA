"""sidecar 请求体构造：把账号行 + 解密凭据拼成 `/switch` 载荷。

单独成模块的原因：切号 API 与自动轮换都要用同一份构造逻辑，而 API 层
（`ofa.api.switch`）与账号层（`ofa.accounts.rotate`）不应互相 import。

安全：函数只在内存里处理明文 token，不写日志、不进返回值以外的位置。
"""
from __future__ import annotations

from typing import Any


def secrets_profile(secrets: dict[str, Any]) -> dict[str, Any]:
    """登录时落库的客户端 profile（`raw.profile`），缺省返回空 dict。"""
    raw = secrets.get('raw') if isinstance(secrets.get('raw'), dict) else {}
    profile = raw.get('profile') if isinstance(raw.get('profile'), dict) else {}
    return profile


def account_uid(secrets: dict[str, Any]) -> str:
    """客户端侧 uid：只从解密凭据取（Account DTO 里没有完整 uid）。"""
    return str(secrets.get('uid') or secrets_profile(secrets).get('uid') or '')


def build_switch_payload(
    row: Any,
    secrets: dict[str, Any],
    *,
    target: str,
    restart: bool = True,
    copy_sessions: bool = False,
) -> dict[str, Any]:
    """构造 sidecar `POST /switch` 请求体（token 只在这里短暂出现）。

    `row` 是 accounts 表行；`secrets` 是解密后的凭据。缺少 accessToken 时抛
    `ValueError`，由调用方转成自己的错误类型（API 422 / 轮换失败）。
    """
    token = str(secrets.get('access_token') or '')
    if not token:
        raise ValueError('账号缺少 accessToken，请重新登录')

    profile = secrets_profile(secrets)
    uid = account_uid(secrets)
    domain = str(secrets.get('domain') or profile.get('domain') or '')

    account_obj: dict[str, Any] = {}
    for key in ('uid', 'nickname', 'email', 'enterpriseId', 'enterpriseName'):
        value = profile.get(key)
        if isinstance(value, str) and value and key not in account_obj:
            account_obj[key] = value
    if uid:
        account_obj['uid'] = uid
    if not account_obj.get('nickname'):
        account_obj['nickname'] = row['nickname'] or ''
    if row['enterprise_id'] and 'enterpriseId' not in account_obj:
        account_obj['enterpriseId'] = row['enterprise_id']

    auth_obj: dict[str, Any] = {'tokenType': 'Bearer'}
    if domain:
        auth_obj['domain'] = domain

    return {
        'target': target,
        'account': {
            'id': row['id'],
            'variant': row['variant'],
            'nickname': row['nickname'] or '',
            'accessToken': token,
            'refreshToken': str(secrets.get('refresh_token') or ''),
            'expiresAt': secrets.get('expires_at') or row['token_expires_at'],
            'raw': {'account': account_obj, 'auth': auth_obj},
        },
        'options': {
            'restart': bool(restart),
            # 当前 sidecar 忽略该字段（会话复制是独立接口）；透传但不声称完成
            'copySessions': bool(copy_sessions),
        },
    }
