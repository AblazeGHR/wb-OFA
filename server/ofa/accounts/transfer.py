"""账号导入/导出：本机迁移与备份（不是同步协议）。

安全边界：
- 默认只导出元数据；`includeSecrets=True` 必须显式 `confirm=True`，
  导出的 `accessToken/refreshToken` 等同明文密码，**仅限本机**；
- 任何日志都不打印 token / 完整 uid；
- 导入 apply 才写库，默认 dry-run；单次最多 500 条。
"""
from __future__ import annotations

import logging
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
    def export_accounts(self, *, include_secrets: bool = False) -> dict[str, Any]:
        exported: list[dict[str, Any]] = []
        for account in self.store.list_public():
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
