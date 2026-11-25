"""扫码登录状态机：start → poll(pending → confirmed) / cancel。

持久化在 `login_flows` 表（服务重启后未完成流程仍可查询；10 分钟保留见契约）。
状态取值与契约一致：pending | scanned | confirmed | expired | error | cancelled。

TODO(upstream): 腾讯没有「已扫码」回调，`scanned` 目前无法产出——轮询要么 pending，
要么直接拿到 token。保留该状态只为契约兼容，不伪造中间态。
"""
from __future__ import annotations

import base64
import io
import json
import logging
from typing import Any, Callable

import segno

from ..config import Settings
from ..db import Database
from ..ids import iso_after, iso_from_epoch, is_past, new_id, now_iso, parse_iso
from ..security import dpapi
from ..security.redact import scrub
from ..tencent import realm
from ..tencent.auth import AuthClient, UpstreamError
from .store import AccountStore

log = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({'confirmed', 'expired', 'error', 'cancelled'})
ACTIVE_STATUSES = frozenset({'pending', 'scanned'})


class LoginConflict(RuntimeError):
    """流程状态冲突（如取消一个已 confirmed 的流程 → HTTP 409）。"""

    code = 'flow_already_confirmed'
    http_status = 409


def qr_data_url(url: str) -> str:
    """把授权链接渲染成 PNG data URL（契约字段 qrImageDataUrl）。"""
    text = (url or '').strip()
    if not text:
        raise UpstreamError('upstream_error', '上游未返回授权链接，无法生成二维码')
    try:
        qr = segno.make(text, error='m')
        buffer = io.BytesIO()
        qr.save(buffer, kind='png', scale=6, border=2)
    except Exception as exc:  # noqa: BLE001 - segno 容量/参数异常统一转为上游错误
        raise UpstreamError('upstream_error', f'二维码生成失败：{type(exc).__name__}') from exc
    encoded = base64.b64encode(buffer.getvalue()).decode('ascii')
    return f'data:image/png;base64,{encoded}'


def token_expiry(data: dict[str, Any]) -> str | None:
    """从 token 响应推导过期时刻（优先绝对时间，其次 expiresIn 秒数）。"""
    raw = data.get('expiresAt')
    if raw is None:
        raw = data.get('expires_at')
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        # 毫秒与秒的启发式：> 1e11 视为毫秒
        seconds = float(raw) / 1000.0 if float(raw) > 1e11 else float(raw)
        return iso_from_epoch(seconds)
    if isinstance(raw, str) and raw.strip():
        parsed = parse_iso(raw)
        if parsed is not None:
            return parsed.isoformat(timespec='seconds')
    expires_in = data.get('expiresIn')
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
        return iso_after(float(expires_in))
    return None


class LoginService:
    def __init__(
        self,
        db: Database,
        store: AccountStore,
        settings: Settings,
        auth: AuthClient | None = None,
        qr_factory: Callable[[str], str] | None = None,
    ) -> None:
        self.db = db
        self.store = store
        self.settings = settings
        self.auth = auth or AuthClient(settings)
        self.qr_factory = qr_factory or qr_data_url

    # ── 查询 ─────────────────────────────────────────────
    def get_flow(self, flow_id: str) -> dict[str, Any] | None:
        row = self.db.query_one('SELECT * FROM login_flows WHERE id = ?', (flow_id,))
        return None if row is None else self._flow_payload(row)

    # ── start ────────────────────────────────────────────
    async def start(self, variant: str, include_auth_url: bool = False) -> tuple[dict[str, Any], bool]:
        """发起登录。返回 (响应体, 是否新建)；同 variant 已有活跃 flow 时复用。"""
        self._prune()
        existing = self._active_flow(variant)
        if existing is not None:
            return self._start_payload(existing, include_auth_url), False

        started = await self.auth.start(variant)
        state_json = json.dumps(
            {'state': started.get('state', ''), 'authUrl': started.get('authUrl', '')},
            ensure_ascii=False,
        )
        flow_id = new_id('flow')
        created_at = now_iso()
        expires_at = iso_after(self.settings.login_flow_ttl_sec)
        with self.db.write() as conn:
            conn.execute(
                'INSERT INTO login_flows (id, variant, status, state_json, account_id, error,'
                ' created_at, expires_at, updated_at) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)',
                (flow_id, variant, 'pending', state_json, created_at, expires_at, created_at),
            )
        row = self.db.query_one('SELECT * FROM login_flows WHERE id = ?', (flow_id,))
        payload = self._start_payload(row, include_auth_url)
        log.info('登录流程已创建 id=%s variant=%s', flow_id, variant)
        return payload, True

    # ── poll ─────────────────────────────────────────────
    async def poll(self, flow_id: str) -> dict[str, Any] | None:
        row = self.db.query_one('SELECT * FROM login_flows WHERE id = ?', (flow_id,))
        if row is None:
            return None
        if row['status'] in TERMINAL_STATUSES:
            return self._flow_payload(row)
        if is_past(row['expires_at']):
            return self._finish(row['id'], 'expired', error='登录流程已过期')

        state = self._state(row)
        raw_state = str(state.get('state') or '')
        if not raw_state:
            return self._finish(row['id'], 'error', error='登录流程缺少 state，请重新发起')

        try:
            polled = await self.auth.poll_token(row['variant'], raw_state)
        except UpstreamError as exc:
            return self._finish(row['id'], 'error', error=exc.message)

        if polled is None:
            self._touch(row['id'])
            return self._flow_payload(row)

        access_token, data = polled
        domain = str(data.get('domain') or '')
        if not realm.matches_domain(row['variant'], domain):
            return self._finish(row['id'], 'error', error='登录响应的 domain 与所选版本不一致，已拒绝入库')

        try:
            profile = await self.auth.fetch_profile(row['variant'], raw_state, access_token, domain)
        except UpstreamError as exc:
            return self._finish(row['id'], 'error', error=exc.message)

        profile_domain = str(profile.get('domain') or '')
        if not realm.matches_domain(row['variant'], profile_domain):
            return self._finish(row['id'], 'error', error='账号信息的 domain 与所选版本不一致，已拒绝入库')

        uid = str(profile.get('uid') or '')
        if not uid:
            return self._finish(row['id'], 'error', error='上游未返回 uid，无法落库')
        enterprise_id = str(profile.get('enterpriseId') or profile.get('enterprise_id') or '')
        nickname = str(profile.get('nickname') or '')
        secrets = {
            'access_token': access_token,
            'refresh_token': str(data.get('refreshToken') or data.get('refresh_token') or ''),
            'expires_at': token_expiry(data),
            'domain': domain or profile_domain,
            'uid': uid,
            'enterprise_id': enterprise_id,
            'raw': {'token': data, 'profile': profile},
        }
        try:
            account = self.store.upsert_login(
                variant=row['variant'],
                uid=uid,
                nickname=nickname,
                enterprise_id=enterprise_id,
                token_expires_at=secrets['expires_at'],
                secrets=secrets,
            )
        except dpapi.NotSupported:
            # 非 Windows 不降级明文：明确告诉用户「凭据存不下来」，而不是假装登录失败
            return self._finish(
                row['id'],
                'error',
                error='当前平台不支持 DPAPI 加密，已拒绝以明文保存凭据（not_supported）',
            )
        except dpapi.DpapiError as exc:
            log.warning('凭据加密失败 flow=%s err=%s', flow_id, type(exc).__name__)
            return self._finish(row['id'], 'error', error=f'凭据加密失败：{exc}')
        except Exception as exc:  # noqa: BLE001 - 落库失败要让用户看到原因，而不是「二维码失效」
            log.warning('账号落库失败 flow=%s err=%s', flow_id, type(exc).__name__)
            return self._finish(row['id'], 'error', error=f'账号保存失败：{type(exc).__name__}')
        return self._finish(row['id'], 'confirmed', account_id=account['id'])

    # ── cancel ───────────────────────────────────────────
    def cancel(self, flow_id: str) -> dict[str, Any] | None:
        row = self.db.query_one('SELECT * FROM login_flows WHERE id = ?', (flow_id,))
        if row is None:
            return None
        if row['status'] == 'confirmed':
            raise LoginConflict('登录已完成，无法取消')
        if row['status'] not in TERMINAL_STATUSES:
            self._update(flow_id, status='cancelled')
        return self.get_flow(flow_id)

    # ── 内部 ─────────────────────────────────────────────
    def _active_flow(self, variant: str) -> Any:
        row = self.db.query_one(
            "SELECT * FROM login_flows WHERE variant = ? AND status IN ('pending', 'scanned')"
            ' ORDER BY created_at DESC LIMIT 1',
            (variant,),
        )
        if row is None:
            return None
        if is_past(row['expires_at']):
            self._update(row['id'], status='expired')
            return None
        return row

    def _start_payload(self, row: Any, include_auth_url: bool) -> dict[str, Any]:
        state = self._state(row)
        payload: dict[str, Any] = {
            'flowId': row['id'],
            'variant': row['variant'],
            'qrImageDataUrl': self.qr_factory(str(state.get('authUrl') or '')),
            'expiresAt': row['expires_at'],
            'pollIntervalMs': self.settings.poll_interval_ms,
        }
        if include_auth_url:
            payload['authUrl'] = str(state.get('authUrl') or '') or None
        return payload

    def _flow_payload(self, row: Any) -> dict[str, Any]:
        account = self.store.get_public(row['account_id']) if row['account_id'] else None
        return {
            'flowId': row['id'],
            'status': row['status'],
            'account': account,
            'error': scrub(row['error']) if row['error'] else None,
        }

    def _finish(
        self,
        flow_id: str,
        status: str,
        *,
        error: str | None = None,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        self._update(flow_id, status=status, error=error, account_id=account_id)
        row = self.db.query_one('SELECT * FROM login_flows WHERE id = ?', (flow_id,))
        return self._flow_payload(row)

    def _update(
        self,
        flow_id: str,
        *,
        status: str | None = None,
        error: str | None = None,
        account_id: str | None = None,
    ) -> None:
        sets = ['updated_at = ?']
        params: list[Any] = [now_iso()]
        if status is not None:
            sets.append('status = ?')
            params.append(status)
        if error is not None:
            sets.append('error = ?')
            params.append(scrub(error)[:500])
        if account_id is not None:
            sets.append('account_id = ?')
            params.append(account_id)
        params.append(flow_id)
        with self.db.write() as conn:
            conn.execute(f'UPDATE login_flows SET {", ".join(sets)} WHERE id = ?', params)

    def _touch(self, flow_id: str) -> None:
        with self.db.write() as conn:
            conn.execute('UPDATE login_flows SET updated_at = ? WHERE id = ?', (now_iso(), flow_id))

    def _prune(self) -> None:
        """删除保留期（默认 10 分钟）已过的终态流程。"""
        cutoff = iso_after(-self.settings.login_flow_retention_sec)
        with self.db.write() as conn:
            conn.execute(
                "DELETE FROM login_flows WHERE status IN ('confirmed', 'expired', 'error', 'cancelled')"
                ' AND updated_at < ?',
                (cutoff,),
            )

    @staticmethod
    def _state(row: Any) -> dict[str, Any]:
        try:
            data = json.loads(row['state_json'] or '{}')
        except (TypeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}
