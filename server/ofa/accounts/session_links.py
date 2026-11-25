"""会话关联：本地真源（`session_links` / `session_link_copies`）+ sidecar 同步编排。

职责边界：
- **主服务**拥有关联关系（哪条源会话 → 哪些目标副本、上次同步的基线 hash）；
- **sidecar** 只做「读两边会话 → 判定 → 必要时写入」的同步原语（同步返回 200，不是 job）；
- 删除关联只删这两张表，**不删任何会话**。

安全：同步请求里只有 `accountId / variant / uid`，token 从不参与会话同步。
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Mapping

from ..config import Settings
from ..db import Database
from ..ids import new_id, now_iso
from ..security import dpapi
from ..sidecar.client import SidecarClient, SidecarError
from ..sidecar.payload import account_uid
from .store import AccountStore

log = logging.getLogger(__name__)

SUPPORTED_CLIENTS = ('workbuddy', 'ide', 'vscode')
_DEFAULT_TITLE_PREFIX = '会话 '


class SessionLinkError(Exception):
    """关联操作失败（API 层转成统一错误体）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 422,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = int(status)
        self.details = details or {}


def link_title(title: Any, source_session_id: str) -> str:
    text = str(title or '').strip()
    return text or f'{_DEFAULT_TITLE_PREFIX}{source_session_id}'


class SessionLinkService:
    def __init__(
        self,
        db: Database,
        store: AccountStore,
        settings: Settings,
        sidecar: SidecarClient,
    ) -> None:
        self.db = db
        self.store = store
        self.settings = settings
        self.sidecar = sidecar

    # ── 写：建组（幂等）─────────────────────────────────
    def create(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        client = str(payload.get('client') or '').strip()
        if not client:
            raise SessionLinkError('invalid_request', 'client 不能为空')
        if client not in SUPPORTED_CLIENTS:
            raise SessionLinkError(
                'invalid_request', f"client 不受支持：{client}（{'/'.join(SUPPORTED_CLIENTS)}）"
            )
        source_account_id = str(payload.get('sourceAccountId') or '').strip()
        source_session_id = str(payload.get('sourceSessionId') or '').strip()
        if not source_account_id or not source_session_id:
            raise SessionLinkError('invalid_request', 'sourceAccountId / sourceSessionId 不能为空')
        copies = payload.get('copies')
        if not isinstance(copies, list) or not copies:
            raise SessionLinkError('invalid_request', 'copies 不能为空')
        normalized: list[dict[str, Any]] = []
        for index, item in enumerate(copies):
            if not isinstance(item, Mapping):
                raise SessionLinkError('invalid_request', f'copies[{index}] 必须是对象')
            account_id = str(item.get('accountId') or '').strip()
            session_id = str(item.get('sessionId') or '').strip()
            if not account_id or not session_id:
                raise SessionLinkError('invalid_request', f'copies[{index}] 缺少 accountId/sessionId')
            normalized.append(
                {
                    'accountId': account_id,
                    'sessionId': session_id,
                    'baselineHash': str(item.get('baselineHash') or '') or None,
                }
            )

        stamp = now_iso()
        title = link_title(payload.get('title'), source_session_id)
        with self.db.write() as conn:
            row = conn.execute(
                'SELECT id FROM session_links WHERE client = ? AND source_account_id = ?'
                ' AND source_session_id = ?',
                (client, source_account_id, source_session_id),
            ).fetchone()
            if row is None:
                link_id = new_id('link')
                conn.execute(
                    'INSERT INTO session_links (id, client, source_account_id, source_session_id,'
                    ' title, baseline_hash, created_at, updated_at)'
                    ' VALUES (?, ?, ?, ?, ?, NULL, ?, ?)',
                    (link_id, client, source_account_id, source_session_id, title, stamp, stamp),
                )
            else:
                link_id = row['id']
                conn.execute(
                    'UPDATE session_links SET title = ?, updated_at = ? WHERE id = ?',
                    (title, stamp, link_id),
                )
            for copy in normalized:
                conn.execute(
                    'INSERT INTO session_link_copies (link_id, account_id, session_id,'
                    ' baseline_hash, status, updated_at) VALUES (?, ?, ?, ?, ?, ?)'
                    ' ON CONFLICT(link_id, account_id) DO UPDATE SET'
                    ' session_id = excluded.session_id,'
                    ' baseline_hash = COALESCE(excluded.baseline_hash, session_link_copies.baseline_hash),'
                    ' status = CASE WHEN session_link_copies.session_id = excluded.session_id'
                    " THEN session_link_copies.status ELSE 'pending' END,"
                    ' updated_at = excluded.updated_at',
                    (
                        link_id,
                        copy['accountId'],
                        copy['sessionId'],
                        copy['baselineHash'],
                        'pending',
                        stamp,
                    ),
                )
        link = self.get(link_id)
        assert link is not None  # 刚写入
        return link

    def ensure_from_copy_result(self, result: Mapping[str, Any]) -> list[dict[str, Any]]:
        """复制任务完成后按 sidecar 回执自动建组（失败只 warning，不影响 job）。"""
        suggestion = result.get('linkSuggestion') if isinstance(result.get('linkSuggestion'), dict) else {}
        sidecar_result = {}
        sidecar_job = result.get('sidecar') if isinstance(result.get('sidecar'), dict) else {}
        if isinstance(sidecar_job.get('result'), dict):
            sidecar_result = sidecar_job['result']

        client = str(suggestion.get('client') or result.get('client') or '').strip()
        source_account_id = str(
            suggestion.get('sourceAccountId') or result.get('fromAccountId') or ''
        ).strip()
        if not client or not source_account_id:
            return []

        groups: dict[str, list[dict[str, Any]]] = {}
        for item in sidecar_result.get('copies') or []:
            if not isinstance(item, dict):
                continue
            if str(item.get('status') or '') not in ('copied', 'already'):
                continue
            source_id = str(item.get('sourceId') or '').strip()
            new_id = str(item.get('newId') or '').strip()
            account_id = str(
                item.get('accountId') or suggestion.get('copies', [{}])[0].get('accountId') or ''
            ).strip()
            if source_id and new_id:
                groups.setdefault(source_id, []).append(
                    {'accountId': item.get('accountId') or account_id, 'sessionId': new_id}
                )

        # 回执里没有逐条映射时，退化为「单会话复制」的 suggestion 映射
        if not groups:
            session_ids = result.get('sessionIds') if isinstance(result.get('sessionIds'), list) else []
            suggested = str(suggestion.get('sourceSessionId') or '').strip()
            if suggested:
                session_ids = [suggested]
            target = str(result.get('toAccountId') or '').strip()
            if len(session_ids) == 1 and target:
                entries = [
                    {'accountId': str(item.get('accountId') or target), 'sessionId': str(item.get('sessionId') or '')}
                    for item in (suggestion.get('copies') or [])
                    if isinstance(item, dict) and item.get('sessionId')
                ]
                if entries:
                    groups[str(session_ids[0])] = entries

        links: list[dict[str, Any]] = []
        for source_session_id, copies in groups.items():
            try:
                links.append(
                    self.create(
                        {
                            'client': client,
                            'sourceAccountId': source_account_id,
                            'sourceSessionId': source_session_id,
                            'copies': copies,
                        }
                    )
                )
            except SessionLinkError as exc:
                log.warning('自动建会话关联失败 source=%s: %s', source_session_id, exc.message)
            except Exception:  # noqa: BLE001 - 自动动作不能影响复制任务
                log.warning('自动建会话关联异常 source=%s', source_session_id, exc_info=True)
        if links:
            log.info('复制后已建会话关联 %s 组（client=%s）', len(links), client)
        return links

    # ── 读 ───────────────────────────────────────────────
    def get(self, link_id: str) -> dict[str, Any] | None:
        row = self.db.query_one('SELECT * FROM session_links WHERE id = ?', (link_id,))
        if row is None:
            return None
        copies = self.db.query(
            'SELECT account_id, session_id, baseline_hash, status, updated_at'
            ' FROM session_link_copies WHERE link_id = ? ORDER BY rowid ASC',
            (link_id,),
        )
        return {
            'id': row['id'],
            'client': row['client'],
            'sourceAccountId': row['source_account_id'],
            'sourceSessionId': row['source_session_id'],
            'title': row['title'] or '',
            'baselineHash': row['baseline_hash'],
            'createdAt': row['created_at'],
            'updatedAt': row['updated_at'],
            'copies': [
                {
                    'accountId': copy['account_id'],
                    'sessionId': copy['session_id'],
                    'baselineHash': copy['baseline_hash'],
                    'status': copy['status'],
                    'updatedAt': copy['updated_at'],
                }
                for copy in copies
            ],
        }

    def list(self, client: str | None = None) -> list[dict[str, Any]]:
        if client:
            rows = self.db.query(
                'SELECT id FROM session_links WHERE client = ? ORDER BY updated_at DESC, rowid DESC',
                (client,),
            )
        else:
            rows = self.db.query(
                'SELECT id FROM session_links ORDER BY updated_at DESC, rowid DESC'
            )
        return [link for row in rows if (link := self.get(row['id'])) is not None]

    # ── 删 ───────────────────────────────────────────────
    def delete(self, link_id: str) -> bool:
        with self.db.write() as conn:
            cursor = conn.execute('DELETE FROM session_links WHERE id = ?', (link_id,))
            return cursor.rowcount > 0

    # ── 同步 ─────────────────────────────────────────────
    async def sync(
        self,
        link_id: str,
        *,
        overwrite: bool = False,
        target_account_id: str | None = None,
    ) -> dict[str, Any]:
        link = self.get(link_id)
        if link is None:
            raise SessionLinkError('link_not_found', '会话关联不存在', status=404)

        copies: Iterable[dict[str, Any]] = link['copies']
        if target_account_id:
            copies = [copy for copy in copies if copy['accountId'] == target_account_id]
            if not copies:
                raise SessionLinkError(
                    'invalid_request', f'关联里没有目标账号 {target_account_id} 的副本'
                )
        copies = list(copies)

        contexts: dict[str, tuple[dict[str, Any] | None, SessionLinkError | None]] = {}

        def context(account_id: str) -> tuple[dict[str, Any] | None, SessionLinkError | None]:
            if account_id not in contexts:
                try:
                    contexts[account_id] = (self._account_context(account_id), None)
                except SessionLinkError as exc:
                    contexts[account_id] = (None, exc)
            return contexts[account_id]

        source_context, source_error = context(link['sourceAccountId'])
        results: list[dict[str, Any]] = []
        applied_any = False

        for copy in copies:
            if source_error is not None:
                results.append(_failed(copy, source_error.code, source_error.message))
                continue
            target_context, target_error = context(copy['accountId'])
            if target_error is not None:
                results.append(_failed(copy, target_error.code, target_error.message))
                continue
            body = {
                'client': link['client'],
                'link': {
                    'sourceAccountId': link['sourceAccountId'],
                    'sourceSessionId': link['sourceSessionId'],
                    'copies': [
                        {
                            'accountId': item['accountId'],
                            'sessionId': item['sessionId'],
                            'updatedAt': item['updatedAt'],
                            'baselineHash': item['baselineHash'],
                        }
                        for item in link['copies']
                    ],
                },
                'targetAccountId': copy['accountId'],
                'options': {'overwrite': bool(overwrite)},
                'sourceAccount': source_context,
                'targetAccount': target_context,
            }
            try:
                payload = await self.sidecar.sync_sessions(
                    body, timeout=float(self.settings.session_sync_timeout_sec)
                )
            except SidecarError as exc:
                code = 'sync_timeout' if exc.code == 'sidecar_unavailable' and '超时' in exc.message else exc.code
                log.info(
                    '会话同步失败 link=%s account=%s code=%s',
                    link_id,
                    copy['accountId'],
                    code,
                )
                results.append(_failed(copy, code, exc.message))
                continue
            except Exception as exc:  # noqa: BLE001 - 单副本异常不影响其余副本
                results.append(_failed(copy, 'sync_failed', f'{type(exc).__name__}'))
                continue

            self._apply_sync(link_id, copy['accountId'], payload)
            applied_any = True
            results.append(
                {
                    'accountId': copy['accountId'],
                    'sessionId': copy['sessionId'],
                    'status': str(payload.get('status') or 'unknown'),
                    'appended': int(payload.get('appended') or 0),
                    'overwritten': bool(payload.get('overwritten')),
                    'conflict': payload.get('conflict'),
                    'newBaselineHash': payload.get('newBaselineHash'),
                    'targetAhead': bool(payload.get('targetAhead')),
                    'error': None,
                }
            )

        if applied_any:
            self._touch_link(link_id)
        failed = sum(1 for item in results if item.get('error'))
        return {
            'linkId': link_id,
            'ok': failed == 0,
            'failed': failed,
            'results': results,
        }

    # ── 内部 ─────────────────────────────────────────────
    def _account_context(self, account_id: str) -> dict[str, Any]:
        row = self.store.get_row(account_id)
        if row is None:
            raise SessionLinkError('account_not_found', f'账号不存在：{account_id}', status=404)
        try:
            secrets = self.store.get_secrets(account_id) or {}
        except dpapi.NotSupported as exc:
            raise SessionLinkError('not_supported', str(exc), status=501) from None
        except dpapi.DpapiError as exc:
            raise SessionLinkError(
                'dpapi_error', f'凭据解密失败：{type(exc).__name__}', status=500
            ) from None
        uid = account_uid(secrets)
        if not uid:
            raise SessionLinkError('missing_uid', '账号凭据缺少 uid，无法定位客户端会话')
        return {'accountId': row['id'], 'uid': uid, 'variant': row['variant']}

    def _apply_sync(self, link_id: str, account_id: str, payload: Mapping[str, Any]) -> None:
        status = str(payload.get('status') or 'noop')
        new_hash = payload.get('newBaselineHash')
        baseline = str(new_hash) if isinstance(new_hash, str) and new_hash else None
        updated_at = str(payload.get('newUpdatedAt') or '') or now_iso()
        with self.db.write() as conn:
            conn.execute(
                'UPDATE session_link_copies SET status = ?, baseline_hash = COALESCE(?, baseline_hash),'
                ' updated_at = ? WHERE link_id = ? AND account_id = ?',
                (status, baseline, updated_at, link_id, account_id),
            )

    def _touch_link(self, link_id: str) -> None:
        with self.db.write() as conn:
            conn.execute(
                'UPDATE session_links SET updated_at = ? WHERE id = ?', (now_iso(), link_id)
            )


def _failed(copy: Mapping[str, Any], code: str, message: str) -> dict[str, Any]:
    return {
        'accountId': copy.get('accountId'),
        'sessionId': copy.get('sessionId'),
        'status': 'failed',
        'appended': 0,
        'overwritten': False,
        'conflict': None,
        'newBaselineHash': None,
        'targetAhead': False,
        'error': {'code': code, 'message': message},
    }
