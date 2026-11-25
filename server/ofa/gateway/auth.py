"""网关密钥校验：`Authorization: Bearer <key>` → `api_keys` 行 → 请求上下文。

规则（docs/DB_SCHEMA.md 的 `api_keys` / `api_key_ips`）：

- 只存 `sha256(key)`；明文只在创建时返回一次（CRUD 在后续片，本片只读校验）；
- `disabled` / `expires_at` 过期 → 401；
- `variant_limit`（cn/ai）限制可路由的账号版本；
- `model_allowlist_json` 为模型白名单（空表示不限）；
- `ip_allowlist_json` 为 IP/网段白名单（空表示不限）；`max_ips` 限制「同一密钥能用的
  不同 IP 数」，超过则 403（首次出现的 IP 记入 `api_key_ips`）；
- `token_quota` 与 `tokens_used` 比较，超了 429。

错误一律走 `gateway.errors`（OpenAI 原生错误体），不能套管理端的契约错误体。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from ..config import Settings
from ..db import Database
from ..ids import is_past, now_iso, seconds_since
from . import errors

log = logging.getLogger(__name__)

#: 同一密钥的 IP 记录与 last_used 的写库节流（秒）：不值得每请求写一次 SQLite。
TOUCH_INTERVAL_SEC = 60


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class ApiKeyContext:
    """一次请求的密钥上下文（不含明文，也不含完整 hash 之外的秘密）。"""

    key_id: str
    name: str = ''
    variant_limit: str | None = None
    model_allowlist: frozenset[str] | None = None
    ip_allowlist: tuple[str, ...] = ()
    token_quota: int | None = None
    tokens_used: int = 0
    is_admin: bool = False
    client_ip: str = ''
    prefix: str = ''

    @property
    def label(self) -> str:
        """日志标签：只用前 8 位前缀，绝不打印整把 key。"""
        return self.prefix or ('admin' if self.is_admin else self.key_id)

    def remaining_quota(self) -> int | None:
        if self.token_quota is None or self.token_quota <= 0:
            return None
        return max(0, self.token_quota - self.tokens_used)


def _parse_json_list(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    text = str(raw).strip()
    if not text:
        return []
    try:
        value = json.loads(text)
    except ValueError:
        return []
    return list(value) if isinstance(value, list) else []


def ip_matches(client_ip: str, allowlist: tuple[str, ...]) -> bool:
    """IP 是否命中白名单（支持单 IP 与 CIDR；空名单视为不限）。"""
    if not allowlist:
        return True
    try:
        address = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for entry in allowlist:
        text = str(entry or '').strip()
        if not text:
            continue
        try:
            if '/' in text:
                if address in ipaddress.ip_network(text, strict=False):
                    return True
            elif address == ipaddress.ip_address(text):
                return True
        except ValueError:
            continue
    return False


class ApiKeyService:
    """`api_keys` 的只读校验 + 用量写回（CRUD 留给后续片）。"""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ── 校验入口 ─────────────────────────────────────────
    def authenticate(self, *, raw_key: str, client_ip: str = '') -> ApiKeyContext:
        key = (raw_key or '').strip()
        if not key:
            raise errors.invalid_api_key('Missing API key. Provide it as "Authorization: Bearer <key>".')

        admin_token = self.settings.admin_token
        if admin_token and hmac.compare_digest(key, admin_token):
            # 管理 token 可临时当网关密钥用（未建密钥时的自测通道），不限额、不落 last_used。
            return ApiKeyContext(key_id='admin', name='admin', is_admin=True, client_ip=client_ip)

        row = self.db.query_one('SELECT * FROM api_keys WHERE key_hash = ?', (hash_key(key),))
        if row is None:
            raise errors.invalid_api_key()
        if int(row['disabled'] or 0):
            raise errors.invalid_api_key('This API key has been disabled.')
        if row['expires_at'] and is_past(row['expires_at']):
            raise errors.invalid_api_key('This API key has expired.')

        allowlist = tuple(str(item) for item in _parse_json_list(row['ip_allowlist_json']))
        if not ip_matches(client_ip, allowlist):
            raise errors.ip_not_allowed(client_ip)
        self._enforce_max_ips(row, client_ip)

        model_list = _parse_json_list(row['model_allowlist_json'])
        allow_models = frozenset(str(item) for item in model_list) if model_list else None
        ctx = ApiKeyContext(
            key_id=str(row['id']),
            name=str(row['name'] or ''),
            variant_limit=(str(row['variant_limit']) if row['variant_limit'] else None),
            model_allowlist=allow_models,
            ip_allowlist=allowlist,
            token_quota=(int(row['token_quota']) if row['token_quota'] is not None else None),
            tokens_used=int(row['tokens_used'] or 0),
            client_ip=client_ip,
            prefix=str(row['prefix'] or ''),
        )
        if ctx.remaining_quota() == 0:
            raise errors.quota_exhausted()
        self._touch_last_used(row, client_ip)
        return ctx

    # ── 规则 ─────────────────────────────────────────────
    def check_model(self, ctx: ApiKeyContext, model: str) -> None:
        if ctx.is_admin:
            return
        if ctx.model_allowlist is not None and model not in ctx.model_allowlist:
            raise errors.model_not_allowed(model)

    def check_model_names(self, ctx: ApiKeyContext, *names: str) -> None:
        """请求名与其别名目标**任一**在白名单内即放行。

        允许密钥只登记真实模型、客户端用别名调用；错误体里报**请求名**
        （客户端看到的那个），不暴露别名映射。
        """
        if ctx.is_admin or ctx.model_allowlist is None:
            return
        candidates = [name for name in names if name]
        if any(name in ctx.model_allowlist for name in candidates):
            return
        raise errors.model_not_allowed(candidates[0] if candidates else '')

    def check_variant(self, ctx: ApiKeyContext) -> str | None:
        """返回该密钥允许的 variant（None = 不限）。"""
        if ctx.is_admin:
            return None
        return ctx.variant_limit

    def record_usage(self, ctx: ApiKeyContext, tokens: int) -> None:
        """把本次用量累加进 `tokens_used`（配额判定靠它）。"""
        if ctx.is_admin or tokens <= 0:
            return
        try:
            with self.db.write() as conn:
                conn.execute(
                    'UPDATE api_keys SET tokens_used = tokens_used + ? WHERE id = ?',
                    (int(tokens), ctx.key_id),
                )
        except Exception:  # noqa: BLE001 - 计量失败不该影响已经生成的回复
            log.warning('用量写回失败 key=%s', ctx.label)

    # ── IP 记账 ──────────────────────────────────────────
    def _enforce_max_ips(self, row: Any, client_ip: str) -> None:
        max_ips = row['max_ips']
        if max_ips is None or not client_ip:
            return
        try:
            limit = int(max_ips)
        except (TypeError, ValueError):
            return
        if limit <= 0:
            return
        key_id = str(row['id'])
        existing = self.db.query_one(
            'SELECT 1 FROM api_key_ips WHERE key_id = ? AND ip = ?', (key_id, client_ip)
        )
        if existing is not None:
            return
        used = int(self.db.scalar('SELECT COUNT(*) FROM api_key_ips WHERE key_id = ?', (key_id,)) or 0)
        if used >= limit:
            raise errors.ip_not_allowed(client_ip)
        self._upsert_ip(key_id, client_ip)

    def _upsert_ip(self, key_id: str, client_ip: str) -> None:
        stamp = now_iso()
        try:
            with self.db.write() as conn:
                conn.execute(
                    'INSERT INTO api_key_ips (key_id, ip, first_seen, last_seen) VALUES (?, ?, ?, ?)'
                    ' ON CONFLICT(key_id, ip) DO UPDATE SET last_seen = excluded.last_seen',
                    (key_id, client_ip, stamp, stamp),
                )
        except Exception:  # noqa: BLE001
            log.warning('IP 记录写入失败 key=%s', key_id)

    def _touch_last_used(self, row: Any, client_ip: str) -> None:
        """节流更新 last_used_at / last_seen（60s 内不重复写）。"""
        key_id = str(row['id'])
        stamp = now_iso()
        try:
            recent = self.db.query_one(
                'SELECT last_seen FROM api_key_ips WHERE key_id = ? AND ip = ?', (key_id, client_ip)
            )
            if recent is None:
                self._upsert_ip(key_id, client_ip)
            else:
                age = seconds_since(recent['last_seen'])
                if age is None or age > TOUCH_INTERVAL_SEC:
                    with self.db.write() as conn:
                        conn.execute(
                            'UPDATE api_key_ips SET last_seen = ? WHERE key_id = ? AND ip = ?',
                            (stamp, key_id, client_ip),
                        )
            last_used = row['last_used_at']
            age = seconds_since(last_used) if last_used else None
            if age is None or age > TOUCH_INTERVAL_SEC:
                with self.db.write() as conn:
                    conn.execute('UPDATE api_keys SET last_used_at = ? WHERE id = ?', (stamp, key_id))
        except Exception:  # noqa: BLE001 - 记账失败不影响请求
            log.debug('last_used 更新失败 key=%s', key_id)


def _client_host(request: Request) -> str:
    client = request.client
    return '' if client is None else str(client.host or '')


def _extract_key(request: Request) -> str:
    header = request.headers.get('authorization') or ''
    scheme, _, provided = header.partition(' ')
    if scheme.lower() == 'bearer' and provided.strip():
        return provided.strip()
    return (request.headers.get('x-api-key') or '').strip()


def require_api_key(request: Request) -> ApiKeyContext:
    """FastAPI 依赖：从请求里取密钥并校验（失败抛 OpenAI 错误体）。"""
    runtime = getattr(request.app.state, 'runtime', None)
    if runtime is None:  # pragma: no cover - 装配错误
        raise errors.upstream_error('service not initialized', status_code=500)
    raw = _extract_key(request)
    if not raw:
        raise errors.invalid_api_key('Missing API key. Provide it as "Authorization: Bearer <key>".')
    return runtime.gateway.keys.authenticate(raw_key=raw, client_ip=_client_host(request))
