"""版本身份（cn / ai）与端点、请求头。

端点与请求头对齐参考实现 `workbuddy-manager/server/services/realm.py` + `tencent.py`
（MIT，只读参考）：
- 国内版 chat/登录域：`copilot.tencent.com`；billing 域：`www.codebuddy.cn`
- 国际版两者都是 `www.workbuddy.ai`
- 登录接口：`POST {chat}/v2/plugin/auth/state?platform=...`、
  `GET {chat}/v2/plugin/auth/token?state=...`、`GET {chat}/v2/plugin/login/account?state=...`

TODO(upstream): `platform` 参数两份参考实现不一致：
workbuddy-manager 用 `CLI`，workbuddy-switch 的 Rust 侧用 `workbuddy` / `workbuddy-ai`。
M1 先跟 manager（它是最贴合直连采集的实现），若实测取不到 state 再切到 workbuddy 形态。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

CN = 'cn'
AI = 'ai'
VARIANTS = (CN, AI)

CLIENT_VERSION = '5.5.4'
CLI_VERSION = '2.137.1'


def _env(key: str, default: str) -> str:
    return (os.environ.get(key) or '').strip().rstrip('/') or default


@dataclass(frozen=True, slots=True)
class Realm:
    variant: str
    chat_base: str
    billing_base: str
    origin: str
    platform: str
    accept_language: str
    ua_platform: str


def realm_for(variant: str) -> Realm:
    if variant == CN:
        return Realm(
            variant=CN,
            chat_base=_env('OFA_CN_CHAT_BASE', 'https://copilot.tencent.com'),
            billing_base=_env('OFA_CN_BILLING_BASE', 'https://www.codebuddy.cn'),
            origin='https://www.codebuddy.cn',
            platform='CLI',
            accept_language='zh-CN',
            ua_platform='WorkBuddy',
        )
    if variant == AI:
        return Realm(
            variant=AI,
            chat_base=_env('OFA_AI_CHAT_BASE', 'https://www.workbuddy.ai'),
            billing_base=_env('OFA_AI_BILLING_BASE', 'https://www.workbuddy.ai'),
            origin='https://www.workbuddy.ai',
            platform='CLI',
            accept_language='en-US',
            ua_platform='WorkBuddy AI',
        )
    raise ValueError(f'未知 variant：{variant}')


def client_version() -> str:
    return _env('OFA_CLIENT_VERSION', CLIENT_VERSION)


def cli_version() -> str:
    return _env('OFA_CLI_VERSION', CLI_VERSION)


def chat_base(variant: str) -> str:
    return realm_for(variant).chat_base


def billing_base(variant: str) -> str:
    return realm_for(variant).billing_base


def user_agent(variant: str) -> str:
    """chat 域 UA：`WorkBuddy/<ver> <platform>/<ver> CLI/<cli>`（对齐参考实现）。"""
    realm = realm_for(variant)
    ver = client_version()
    return f'WorkBuddy/{ver} {realm.ua_platform}/{ver} CLI/{cli_version()}'


def billing_user_agent() -> str:
    """billing 域 UA：单段 `WorkBuddy/<ver>`（官方客户端在这类接口覆写 UA）。"""
    return f'WorkBuddy/{client_version()}'


def device_fingerprint_headers(uid: str | None) -> dict[str, str]:
    """按账号稳定派生的设备指纹头（每账号一台固定虚拟设备，跨重启恒定）。"""
    value = str(uid or '').strip()
    if not value:
        return {}

    def derive(purpose: str) -> str:
        return hashlib.sha256(f'wb2a:{purpose}:{value}'.encode()).hexdigest()[:36]

    return {'X-Machine-ID': derive('machine'), 'X-Session-ID': derive('session')}


def headers(variant: str, token: str | None = None, uid: str | None = None) -> dict[str, str]:
    """该版本的通用请求头（Origin/Referer/UA/Accept-Language 随版本变）。"""
    realm = realm_for(variant)
    result = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Accept-Language': realm.accept_language,
        'X-Requested-With': 'XMLHttpRequest',
        'X-CodeBuddy-Request': '1',
        'User-Agent': user_agent(variant),
        'Origin': realm.origin,
        'Referer': f'{realm.origin}/',
    }
    if token:
        result['Authorization'] = f'Bearer {token}'
    result.update(device_fingerprint_headers(uid))
    return result


def billing_headers(variant: str, secrets: dict | None = None) -> dict[str, str]:
    """billing 域请求头：通用头 + 身份头（X-User-Id / X-Enterprise-Id / X-Domain 等）。"""
    data = secrets if isinstance(secrets, dict) else {}
    token = str(data.get('access_token') or data.get('accessToken') or '')
    uid = str(data.get('uid') or '')
    result = headers(variant, token or None, uid or None)
    result['User-Agent'] = billing_user_agent()
    if uid:
        result['X-User-Id'] = uid
    enterprise_id = str(data.get('enterprise_id') or data.get('enterpriseId') or '')
    if enterprise_id:
        result['X-Enterprise-Id'] = enterprise_id
        result['X-Tenant-Id'] = enterprise_id
    domain = str(data.get('domain') or '')
    if domain:
        result['X-Domain'] = domain
    device_token = str(data.get('device_token') or '')
    if device_token:
        result['X-Device-Token'] = device_token
    return result


def billing_paths(variant: str, kind: str) -> list[str]:
    """billing 路径候选。两边顺序相反（国际版无 `/v2` 优先），照参考实现。"""
    suffix = {
        'user-resource': 'get-user-resource',
        'daily-checkin': 'daily-checkin',
        'checkin-activity-status': 'checkin-activity-status',
        'checkin-status': 'checkin-status',
    }[kind]
    if variant == AI:
        return [f'/billing/meter/{suffix}', f'/v2/billing/meter/{suffix}']
    return [f'/v2/billing/meter/{suffix}']


def state_path(variant: str) -> str:
    return '/v2/plugin/auth/state'


def token_path(variant: str) -> str:
    return '/v2/plugin/auth/token'


def account_path(variant: str) -> str:
    return '/v2/plugin/login/account'


def has_ai_domain(domain: str) -> bool:
    value = (domain or '').strip().lower()
    return value == 'workbuddy.ai' or value.endswith('.workbuddy.ai')


def matches_domain(variant: str, domain: str) -> bool:
    """响应 domain 是否与发起档位一致（防止把国际版 token 写进国内版账号）。

    空 domain 视为一致（部分上游响应不带该字段）。
    """
    value = (domain or '').strip()
    if not value:
        return True
    return has_ai_domain(value) if variant == AI else not has_ai_domain(value)
