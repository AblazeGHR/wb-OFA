"""账号导入/导出：本机迁移与备份（不是同步协议）。

安全边界：
- 默认只导出元数据；`includeSecrets=True` 必须显式 `confirm=True`，
  导出的 `accessToken/refreshToken` 等同明文密码，**仅限本机**；
- 任何日志都不打印 token / 完整 uid；
- 导入 apply 才写库，默认 dry-run；单次最多 500 条。
"""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse
from typing import Any, Iterable

from ..ids import now_iso
from ..security.redact import mask_uid
from .store import AccountStore

log = logging.getLogger(__name__)

EXPORT_VERSION = 1
MAX_IMPORT_ACCOUNTS = 500

# 导出/导入只带这些凭据字段（白名单，绝不透传任意内部结构）
_SECRET_KEYS = (
    'access_token',
    'refresh_token',
    'expires_at',
    'domain',
    'enterprise_id',
    'uid',
    'raw',
)


def _secrets_payload(secrets: dict[str, Any]) -> dict[str, Any]:
    return {key: secrets[key] for key in _SECRET_KEYS if key in secrets}


def _uid_from_secrets(secrets: dict[str, Any]) -> str:
    uid = str(secrets.get('uid') or '')
    if uid:
        return uid
    raw = secrets.get('raw') if isinstance(secrets.get('raw'), dict) else {}
    profile = raw.get('profile') if isinstance(raw.get('profile'), dict) else {}
    return str(profile.get('uid') or '')


class AccountTransferService:
    def __init__(self, store: AccountStore) -> None:
        self.store = store

    # ── 导出 ─────────────────────────────────────────────
    def export_accounts(
        self, *, include_secrets: bool = False, account_id: str | None = None
    ) -> dict[str, Any]:
        exported: list[dict[str, Any]] = []
        if account_id:
            one = self.store.get_public(account_id)
            accounts = [one] if one is not None else []
        else:
            accounts = self.store.list_public()
        for account in accounts:
            try:
                secrets = self.store.get_secrets(account['id']) or {}
            except Exception as exc:  # noqa: BLE001 - 单个账号解密失败不影响其它账号
                log.warning('导出跳过账号 %s：凭据不可读（%s）', account['id'], type(exc).__name__)
                continue
            uid = _uid_from_secrets(secrets)
            if not uid:
                log.warning('导出跳过账号 %s：凭据里没有 uid', account['id'])
                continue
            item: dict[str, Any] = {
                'variant': account['variant'],
                'uid': uid,
                'nickname': account['nickname'],
                'tokenExpiresAt': account['tokenExpiresAt'],
            }
            if include_secrets:
                item['secrets'] = _secrets_payload(secrets)
            exported.append(item)
        return {
            'version': EXPORT_VERSION,
            'exportedAt': now_iso(),
            'accounts': exported,
        }

    # ── 导入 ─────────────────────────────────────────────
    def import_accounts(
        self,
        items: Iterable[Any],
        *,
        dry_run: bool = True,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        summary = {'create': 0, 'update': 0, 'skip': 0, 'invalid': 0}
        for index, item in enumerate(items):
            result = self._import_one(index, item, dry_run=dry_run, overwrite=overwrite)
            summary[result['status']] += 1
            results.append(result)
        if not dry_run and (summary['create'] or summary['update']):
            self.store.audit('account.import', detail={'counts': dict(summary)})
        return {'dryRun': dry_run, 'overwrite': overwrite, 'results': results, 'summary': summary}

    def _import_one(
        self,
        index: int,
        item: Any,
        *,
        dry_run: bool,
        overwrite: bool,
    ) -> dict[str, Any]:
        def fail(reason: str, *, variant: str = '', uid: str = '') -> dict[str, Any]:
            return {
                'index': index,
                'variant': variant,
                'uidMasked': mask_uid(uid) if uid else '',
                'status': 'invalid',
                'reason': reason,
                'accountId': None,
            }

        if not isinstance(item, dict):
            return fail('条目必须是对象')
        variant = str(item.get('variant') or '')
        if variant not in ('cn', 'ai'):
            return fail(f'variant 不合法：{variant or "-"}', variant=variant)
        secrets = item.get('secrets')
        uid = str(item.get('uid') or '')
        if not uid and isinstance(secrets, dict):
            uid = _uid_from_secrets(secrets)
        if not uid:
            return fail('缺少 uid', variant=variant)
        if item.get('secrets') is not None and not isinstance(secrets, dict):
            return fail('secrets 必须是对象', variant=variant, uid=uid)
        if not isinstance(secrets, dict):
            return fail('缺少 secrets（仅元数据无法导入，需 --with-secrets 导出）', variant=variant, uid=uid)
        if not str(secrets.get('access_token') or ''):
            return fail('secrets 缺少 accessToken', variant=variant, uid=uid)

        existing = self.store.find_id_by_uid(variant, uid)
        if existing and not overwrite:
            return {
                'index': index,
                'variant': variant,
                'uidMasked': mask_uid(uid),
                'status': 'skip',
                'reason': '账号已存在（overwrite=false）',
                'accountId': existing,
            }
        status = 'update' if existing else 'create'
        account_id = existing
        if not dry_run:
            try:
                account = self.store.upsert_login(
                    variant=variant,
                    uid=uid,
                    nickname=str(item.get('nickname') or ''),
                    enterprise_id=str(
                        secrets.get('enterprise_id') or item.get('enterpriseId') or ''
                    ),
                    token_expires_at=item.get('tokenExpiresAt'),
                    secrets=secrets,
                )
            except Exception as exc:  # noqa: BLE001 - 单条失败不能中断整批
                return fail(f'写入失败：{type(exc).__name__}', variant=variant, uid=uid)
            account_id = account['id']
        return {
            'index': index,
            'variant': variant,
            'uidMasked': mask_uid(uid),
            'status': status,
            'reason': '',
            'accountId': account_id,
        }

class TokenImportError(Exception):
    """官方 token 解析/校验失败（API 层转 422）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    parts = token.split('.')
    if len(parts) != 3 or not all(parts):
        raise TokenImportError('invalid_token', '不是合法的 JWT（需要 header.payload.signature 三段）')
    try:
        padded = parts[1] + '=' * (-len(parts[1]) % 4)
        raw = base64.urlsafe_b64decode(padded.encode('ascii'))
        payload = json.loads(raw.decode('utf-8'))
    except Exception:  # noqa: BLE001 - 解析失败统一报非法 token
        raise TokenImportError('invalid_token', 'JWT payload 无法解析') from None
    if not isinstance(payload, dict):
        raise TokenImportError('invalid_token', 'JWT payload 不是对象')
    return payload


class TokenAccountService:
    """把官方 CODEBUDDY_AUTH_TOKEN（JWT）保存为账号。"""

    def __init__(self, store: AccountStore) -> None:
        self.store = store

    def import_token(
        self,
        token: str,
        *,
        variant: str | None = None,
        nickname: str | None = None,
    ) -> dict[str, Any]:
        raw_token = (token or '').strip()
        if raw_token.lower().startswith('bearer '):
            raw_token = raw_token[7:].strip()
        data = _decode_jwt_payload(raw_token)

        uid = str(data.get('sub') or '').strip()
        if not uid:
            raise TokenImportError('invalid_token', 'JWT 缺少 sub，无法确定账号')
        exp = data.get('exp')
        if not isinstance(exp, (int, float)):
            raise TokenImportError('invalid_token', 'JWT 缺少 exp 到期时间')
        if exp <= datetime.now(timezone.utc).timestamp():
            raise TokenImportError('token_expired', 'Token 已过期，请重新获取')
        expires_at = datetime.fromtimestamp(exp, timezone.utc).isoformat()

        iss = str(data.get('iss') or '').lower()
        if variant is None:
            if 'codebuddy.cn' in iss:
                variant = 'cn'
            elif 'workbuddy' in iss or 'codebuddy.ai' in iss:
                variant = 'ai'
            else:
                raise TokenImportError('invalid_request', '无法从 token 的 iss 判断版本，请显式指定 variant')
        elif variant not in ('cn', 'ai'):
            raise TokenImportError('invalid_request', 'variant 只能是 cn 或 ai')

        domain = urlparse(str(data.get('iss') or '')).hostname or ''
        email = str(data.get('email') or '')
        existing_id = self.store.find_id_by_uid(variant, uid)
        existing = self.store.get_public(existing_id) if existing_id else None
        existing_secrets: dict[str, Any] = {}
        if existing_id:
            try:
                existing_secrets = self.store.get_secrets(existing_id) or {}
            except Exception:  # noqa: BLE001 - 旧凭据解密失败则按新 token 落库
                existing_secrets = {}
        refresh_token = str(existing_secrets.get('refresh_token') or '')
        name = (
            str(nickname or '').strip()
            or str(data.get('nickname') or '').strip()
            or str(data.get('preferred_username') or '').strip()
            or email
            or str((existing or {}).get('nickname') or '').strip()
            or mask_uid(uid)
        )
        secrets: dict[str, Any] = {
            'access_token': raw_token,
            'refresh_token': refresh_token,
            'expires_at': expires_at,
            'domain': domain,
            'uid': uid,
            'raw': {
                'profile': {
                    'uid': uid,
                    'nickname': name,
                    'email': email,
                    'domain': domain,
                }
            },
        }
        account = self.store.upsert_login(
            variant=variant,
            uid=uid,
            nickname=name,
            enterprise_id='',
            token_expires_at=expires_at,
            secrets=secrets,
        )
        self.store.audit(
            'account.token.import',
            target=account['id'],
            detail={'variant': variant, 'created': existing_id is None, 'hasRefreshToken': bool(refresh_token)},
        )
        return {
            'account': self.store.get_public(account['id']),
            'created': existing_id is None,
            'hasRefreshToken': bool(refresh_token),
        }

