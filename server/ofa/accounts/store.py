"""账号库：CRUD、唯一键、加密凭据、对外 DTO。

不变式：
- 唯一键 `(variant, uid_hash)`，`uid_hash = sha256("variant:uid")`；明文 uid 不落库。
- 凭据只以 DPAPI 密文存在 `account_secrets.cipher`，entropy 绑定 `account_id`。
- 任何返回给 API/CLI 的结构都走 `public_account()`，那里根本没有 token 字段。
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Callable

from ..config import Settings
from ..db import Database
from ..ids import now_iso, new_id, seconds_since
from ..security import dpapi
from ..security.redact import mask_uid, scrub
from ..tencent.credits import CreditPackage, decode_packages, packages_json

log = logging.getLogger(__name__)

SECRET_FORMAT = 'json-v1'

_ACCOUNT_COLUMNS = (
    'id, variant, nickname, uid_hash, uid_masked, enterprise_id, status, token_expires_at,'
    ' last_checkin_at, credits_remaining, credits_capacity, credits_soonest_expire_at,'
    ' credits_updated_at, credits_error, credits_packages_json, created_at, updated_at'
)


def uid_hash(variant: str, uid: str) -> str:
    return hashlib.sha256(f'{variant}:{uid}'.encode('utf-8')).hexdigest()


def _credit_number(value: float | int | None) -> int | float | None:
    """积分对外形态：整数去掉小数尾，否则保留两位（对齐参考实现的口径）。"""
    if value is None:
        return None
    number = float(value)
    return int(number) if number.is_integer() else round(number, 2)


def _local_day() -> str:
    return datetime.now().astimezone().date().isoformat()


def is_today(value: str | None) -> bool:
    """ISO 时间戳（带本地偏移）是否属于本地今天；空值/坏值一律 False。"""
    if not value:
        return False
    try:
        return str(value)[:10] == _local_day()
    except Exception:  # noqa: BLE001 - 只做展示，不因脏数据报错
        return False


class AccountStore:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        stale_sec_provider: Callable[[], int] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        # 动态阈值（GET/PUT /api/settings 的 credits.staleSec 热生效）；缺省用静态配置
        self._stale_sec_provider = stale_sec_provider

    def stale_sec(self) -> int:
        if self._stale_sec_provider is not None:
            try:
                return int(self._stale_sec_provider())
            except Exception:  # noqa: BLE001 - 读取设置失败退回默认值
                pass
        return self.settings.credits_stale_sec

    # ── 读 ───────────────────────────────────────────────
    def public_account(self, row: Any) -> dict[str, Any]:
        """把 DB 行转成契约里的 Account（无 token、无完整 uid）。"""
        credits: dict[str, Any] | None = None
        updated_at = row['credits_updated_at']
        error = row['credits_error']
        if updated_at or error:
            age = seconds_since(updated_at) if updated_at else None
            stale = True if age is None else age > self.stale_sec()
            credits = {
                'remaining': row['credits_remaining'],
                'capacity': row['credits_capacity'],
                'soonestExpireAt': row['credits_soonest_expire_at'],
                'packages': decode_packages(row['credits_packages_json']),
                'updatedAt': updated_at,
                'stale': stale,
                'error': scrub(error) if error else None,
            }
        return {
            'id': row['id'],
            'variant': row['variant'],
            'nickname': row['nickname'] or '',
            'uidMasked': row['uid_masked'] or '',
            'status': row['status'],
            'tokenExpiresAt': row['token_expires_at'],
            'credits': credits,
            'lastCheckinAt': row['last_checkin_at'],
            'checkedInToday': is_today(row['last_checkin_at']),
            'createdAt': row['created_at'],
            'updatedAt': row['updated_at'],
        }

    def list_public(self) -> list[dict[str, Any]]:
        """只读快照：单表单查询，不触发任何外部请求（<100ms 预算）。"""
        # 排序用 rowid 兜底：created_at 只有秒精度，同一秒内批量入库的账号若按 ULID
        # 排序，随机段会导致「列表顺序与创建顺序不一致」。rowid 即插入顺序。
        rows = self.db.query(
            f'SELECT {_ACCOUNT_COLUMNS} FROM accounts ORDER BY created_at ASC, rowid ASC'
        )
        return [self.public_account(row) for row in rows]

    def get_public(self, account_id: str) -> dict[str, Any] | None:
        row = self.get_row(account_id)
        return None if row is None else self.public_account(row)

    def get_row(self, account_id: str) -> Any:
        return self.db.query_one(f'SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE id = ?', (account_id,))

    def uid_index(self) -> dict[tuple[str, str], str]:
        """`(variant, uid_hash) → account_id`：给客户端探测回映射用。

        只读；不解密凭据。同一 uid 在同一 variant 下唯一（唯一键保证）。
        """
        rows = self.db.query('SELECT id, variant, uid_hash FROM accounts')
        return {(row['variant'], row['uid_hash']): row['id'] for row in rows}

    def count(self) -> int:
        return int(self.db.scalar('SELECT COUNT(*) FROM accounts') or 0)

    def find_id_by_uid(self, variant: str, uid: str) -> str | None:
        """按 (variant, uid) 查账号 id（导入判重；不落明文 uid）。"""
        if not uid:
            return None
        row = self.db.query_one(
            'SELECT id FROM accounts WHERE variant = ? AND uid_hash = ?',
            (variant, uid_hash(variant, uid)),
        )
        return None if row is None else str(row['id'])

    def rename(self, account_id: str, nickname: str) -> bool:
        """改昵称（只动 nickname/updated_at）；账号不存在返回 False。"""
        with self.db.write() as conn:
            cursor = conn.execute(
                'UPDATE accounts SET nickname = ?, updated_at = ? WHERE id = ?',
                (nickname, now_iso(), account_id),
            )
            return cursor.rowcount > 0

    def list_gateway_accounts(self) -> list[dict[str, Any]]:
        """网关选号用的轻量快照：不解密凭据、不含 token。

        返回 dict（而非 sqlite3.Row）以便网关层在锁外/线程间安全传递。
        `disabled / expired / need_relogin` 也一并返回——过滤是账号池的职责，
        这样「为什么跳过这个号」可以在池里统一记录成选择原因。
        """
        rows = self.db.query(
            'SELECT id, variant, nickname, uid_masked, status, token_expires_at, credits_remaining'
            ' FROM accounts ORDER BY created_at ASC, rowid ASC'
        )
        return [
            {
                'id': row['id'],
                'variant': row['variant'],
                'nickname': row['nickname'] or '',
                'uid_masked': row['uid_masked'] or '',
                'status': row['status'],
                'token_expires_at': row['token_expires_at'],
                'credits_remaining': row['credits_remaining'],
            }
            for row in rows
        ]

    # ── 凭据 ─────────────────────────────────────────────
    def get_secrets(self, account_id: str) -> dict[str, Any] | None:
        """解密账号凭据；不存在返回 None。仅内存中出现明文。"""
        row = self.db.query_one('SELECT cipher, format FROM account_secrets WHERE account_id = ?', (account_id,))
        if row is None:
            return None
        if row['format'] != SECRET_FORMAT:
            raise dpapi.DpapiError(f'未知的凭据格式：{row["format"]}')
        return dpapi.open_json(row['cipher'], account_id)

    def save_secrets(self, conn: Any, account_id: str, secrets: dict[str, Any]) -> None:
        cipher = dpapi.seal_json(secrets, account_id)
        conn.execute(
            'INSERT INTO account_secrets (account_id, cipher, format, updated_at) VALUES (?, ?, ?, ?)'
            ' ON CONFLICT(account_id) DO UPDATE SET cipher = excluded.cipher,'
            ' format = excluded.format, updated_at = excluded.updated_at',
            (account_id, cipher, SECRET_FORMAT, now_iso()),
        )

    def update_tokens(
        self,
        account_id: str,
        *,
        secrets: dict[str, Any],
        token_expires_at: str | None = None,
        expect_refresh_token: str | None = None,
    ) -> bool:
        """网关刷新 token 后的原子写回。

        `expect_refresh_token` 非 None 时先比对库里当前的 refreshToken：不一致说明
        并发请求已经刷新过，本次放弃写回（返回 False），避免用旧快照覆盖新 token。
        `token_expires_at` 为 None 时**保留原到期时间**（上游偶尔不回 expiresIn，
        写成 NULL 会让「是否过期」判定漂移）。密文与到期时间在同一事务内落库。
        """
        stamp = now_iso()
        with self.db.write() as conn:
            row = conn.execute(
                'SELECT cipher, format FROM account_secrets WHERE account_id = ?', (account_id,)
            ).fetchone()
            if row is None:
                return False
            if row['format'] != SECRET_FORMAT:
                raise dpapi.DpapiError(f'未知的凭据格式：{row["format"]}')
            if expect_refresh_token is not None:
                current = dpapi.open_json(row['cipher'], account_id)
                if str(current.get('refresh_token') or '') != expect_refresh_token:
                    return False
            self.save_secrets(conn, account_id, secrets)
            if token_expires_at is None:
                conn.execute('UPDATE accounts SET updated_at = ? WHERE id = ?', (stamp, account_id))
            else:
                conn.execute(
                    'UPDATE accounts SET token_expires_at = ?, updated_at = ? WHERE id = ?',
                    (token_expires_at, stamp, account_id),
                )
        return True

    # ── 写 ───────────────────────────────────────────────
    def upsert_login(
        self,
        *,
        variant: str,
        uid: str,
        nickname: str,
        enterprise_id: str,
        token_expires_at: str | None,
        secrets: dict[str, Any],
    ) -> dict[str, Any]:
        """登录成功后落库：按 (variant, uid_hash) 新增或更新，并写加密凭据。"""
        if variant not in ('cn', 'ai'):
            raise ValueError(f'非法 variant：{variant}')
        if not uid:
            raise ValueError('uid 不能为空')
        hashed = uid_hash(variant, uid)
        stamp = now_iso()
        with self.db.write() as conn:
            row = conn.execute(
                'SELECT id FROM accounts WHERE variant = ? AND uid_hash = ?', (variant, hashed)
            ).fetchone()
            if row is None:
                account_id = new_id('acc')
                conn.execute(
                    'INSERT INTO accounts (id, variant, nickname, uid_hash, uid_masked, enterprise_id,'
                    ' status, token_expires_at, created_at, updated_at)'
                    ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (
                        account_id,
                        variant,
                        nickname or '',
                        hashed,
                        mask_uid(uid),
                        enterprise_id or None,
                        'active',
                        token_expires_at,
                        stamp,
                        stamp,
                    ),
                )
                action = 'account.login.create'
            else:
                account_id = row['id']
                conn.execute(
                    'UPDATE accounts SET nickname = ?, enterprise_id = ?, status = ?,'
                    ' token_expires_at = ?, updated_at = ? WHERE id = ?',
                    (
                        nickname or '',
                        enterprise_id or None,
                        'active',
                        token_expires_at,
                        stamp,
                        account_id,
                    ),
                )
                action = 'account.login.update'
            self.save_secrets(conn, account_id, secrets)
            self.audit(action, target=account_id, detail={'variant': variant}, conn=conn)
        log.info('账号已落库 id=%s variant=%s uid=%s', account_id, variant, mask_uid(uid))
        return self.public_account(self.get_row(account_id))

    def save_credits(
        self,
        account_id: str,
        *,
        remaining: float | int | None,
        capacity: float | int | None,
        soonest_expire_at: str | None,
        source: str = 'billing',
        reason: str | None = None,
        packages: Sequence[CreditPackage] | None = None,
    ) -> None:
        """写入一次成功的积分查询结果，并留一条 snapshot（余额有变化再记流水）。"""
        stamp = now_iso()
        previous = self.db.scalar('SELECT credits_remaining FROM accounts WHERE id = ?', (account_id,))
        remaining_value = _credit_number(remaining)
        capacity_value = _credit_number(capacity)
        # 查询成功但没有任何积分包时也要写 '[]'，清掉上一次的陈旧明细。
        packages_value = packages_json(packages or ())
        with self.db.write() as conn:
            conn.execute(
                'UPDATE accounts SET credits_remaining = ?, credits_capacity = ?,'
                ' credits_soonest_expire_at = ?, credits_packages_json = ?,'
                ' credits_updated_at = ?, credits_error = NULL,'
                ' updated_at = ? WHERE id = ?',
                (
                    remaining_value,
                    capacity_value,
                    soonest_expire_at,
                    packages_value,
                    stamp,
                    stamp,
                    account_id,
                ),
            )
            conn.execute(
                'INSERT INTO credit_snapshots (account_id, remaining, capacity, soonest_expire_at, source, fetched_at)'
                ' VALUES (?, ?, ?, ?, ?, ?)',
                (account_id, remaining_value, capacity_value, soonest_expire_at, source, stamp),
            )
            if previous is not None and remaining_value is not None:
                delta = int(remaining_value) - int(previous)
                if delta != 0:
                    conn.execute(
                        'INSERT INTO credit_events (account_id, delta, before, after, reason, created_at)'
                        ' VALUES (?, ?, ?, ?, ?, ?)',
                        (account_id, delta, int(previous), int(remaining_value), reason or source, stamp),
                    )

    def credit_history(
        self,
        account_id: str,
        *,
        days: int = 30,
        limit: int = 1000,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """积分历史：事件 + 快照 + 今日/本周/本月消耗汇总（只读）。

        时间窗口用 ISO 字符串比较（应用写入的时间都带同一本地时区偏移）。
        `limit` 上限 1000，避免一次拉爆大账号的历史。
        """
        moment = now or datetime.now().astimezone()
        limit = max(1, min(int(limit), 1000))
        cutoff = (moment - timedelta(days=max(1, int(days)))).isoformat(timespec='seconds')
        events = self.db.query(
            'SELECT created_at, delta, reason, after FROM credit_events'
            ' WHERE account_id = ? AND created_at >= ?'
            ' ORDER BY created_at DESC, id DESC LIMIT ?',
            (account_id, cutoff, limit),
        )
        snapshots = self.db.query(
            'SELECT fetched_at, remaining, capacity FROM credit_snapshots'
            ' WHERE account_id = ? AND fetched_at >= ?'
            ' ORDER BY fetched_at DESC, id DESC LIMIT ?',
            (account_id, cutoff, limit),
        )
        today_start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_start - timedelta(days=today_start.weekday())
        month_start = today_start.replace(day=1)
        # 周一可能落在上个月：取最早边界，避免 WHERE 把本周事件提前排除
        window_start = min(month_start, week_start)
        sums = self.db.query_one(
            'SELECT'
            ' COALESCE(SUM(CASE WHEN created_at >= ? AND delta < 0 THEN -delta ELSE 0 END), 0)'
            '   AS today_used,'
            ' COALESCE(SUM(CASE WHEN created_at >= ? AND delta < 0 THEN -delta ELSE 0 END), 0)'
            '   AS week_used,'
            ' COALESCE(SUM(CASE WHEN created_at >= ? AND delta < 0 THEN -delta ELSE 0 END), 0)'
            '   AS month_used'
            ' FROM credit_events WHERE account_id = ? AND created_at >= ?',
            (
                today_start.isoformat(timespec='seconds'),
                week_start.isoformat(timespec='seconds'),
                month_start.isoformat(timespec='seconds'),
                account_id,
                window_start.isoformat(timespec='seconds'),
            ),
        )
        return {
            'events': [
                {
                    'at': row['created_at'],
                    'delta': int(row['delta']),
                    'reason': row['reason'] or '',
                    'remaining': row['after'],
                }
                for row in events
            ],
            'snapshots': [
                {
                    'at': row['fetched_at'],
                    'remaining': row['remaining'],
                    'capacity': row['capacity'],
                }
                for row in snapshots
            ],
            'summary': {
                'todayUsed': int(sums['today_used'] or 0) if sums else 0,
                'weekUsed': int(sums['week_used'] or 0) if sums else 0,
                'monthUsed': int(sums['month_used'] or 0) if sums else 0,
            },
        }

    def save_credits_error(self, account_id: str, message: str) -> None:
        """查询失败：**保留旧值**，只写 credits_error（契约要求「失败保留旧值」）。"""
        safe = scrub(message)[:500]
        with self.db.write() as conn:
            conn.execute(
                'UPDATE accounts SET credits_error = ?, updated_at = ? WHERE id = ?',
                (safe, now_iso(), account_id),
            )

    def set_status(self, account_id: str, status: str) -> None:
        with self.db.write() as conn:
            conn.execute(
                'UPDATE accounts SET status = ?, updated_at = ? WHERE id = ?',
                (status, now_iso(), account_id),
            )

    def delete(self, account_id: str) -> bool:
        with self.db.write() as conn:
            cursor = conn.execute('DELETE FROM accounts WHERE id = ?', (account_id,))
            deleted = cursor.rowcount > 0
            if deleted:
                conn.execute('DELETE FROM account_secrets WHERE account_id = ?', (account_id,))
        if deleted:
            log.info('账号已删除 id=%s', account_id)
        return deleted

    # ── 审计 ─────────────────────────────────────────────
    def audit(
        self,
        action: str,
        *,
        target: str | None = None,
        detail: dict[str, Any] | None = None,
        ip: str | None = None,
        conn: Any = None,
    ) -> None:
        """写 audit_logs（登录、删除账号等）。`conn` 非空时复用调用方的事务。"""
        payload = json.dumps(detail or {}, ensure_ascii=False) if detail else None
        record = (action, 'local', target, ip, payload, now_iso())
        sql = (
            'INSERT INTO audit_logs (action, actor, target, ip, detail_json, created_at)'
            ' VALUES (?, ?, ?, ?, ?, ?)'
        )
        if conn is not None:
            conn.execute(sql, record)
        else:
            with self.db.write() as local_conn:
                local_conn.execute(sql, record)

    def update_token_expiry(self, account_id: str, token_expires_at: str | None) -> None:
        with self.db.write() as conn:
            conn.execute(
                'UPDATE accounts SET token_expires_at = ?, updated_at = ? WHERE id = ?',
                (token_expires_at, now_iso(), account_id),
            )

    # ── 续期落库（原子）──────────────────────────────────
    def apply_refresh(
        self,
        account_id: str,
        *,
        secrets: dict[str, Any],
        token_expires_at: str | None,
        status: str = 'active',
    ) -> None:
        """刷新成功：新凭据与新到期时间在**同一个事务**里写回，避免半更新。

        半更新的后果很实际：密文已换新、`token_expires_at` 还是旧的，下一次巡检
        会认为 token 又快过期而立刻再刷一次，白白多打一次上游。
        """
        stamp = now_iso()
        cipher = dpapi.seal_json(secrets, account_id)
        with self.db.write() as conn:
            conn.execute(
                'INSERT INTO account_secrets (account_id, cipher, format, updated_at) VALUES (?, ?, ?, ?)'
                ' ON CONFLICT(account_id) DO UPDATE SET cipher = excluded.cipher,'
                ' format = excluded.format, updated_at = excluded.updated_at',
                (account_id, cipher, SECRET_FORMAT, stamp),
            )
            conn.execute(
                'UPDATE accounts SET token_expires_at = ?, status = ?, updated_at = ? WHERE id = ?',
                (token_expires_at, status, stamp, account_id),
            )
            self.audit(
                'token.refresh',
                target=account_id,
                detail={'status': status},
                conn=conn,
            )

    # ── 签到/保活日志 ────────────────────────────────────
    def mark_checked_in(self, account_id: str, at: str | None = None) -> None:
        """记录「今日已签到」：写 `last_checkin_at`（不影响 updated_at/账号状态）。

        签到成功、上游幂等「已签到」、以及状态探测确认今日已签到时都会调用；
        卡片与 CLI 的「最后签到 / 今日已签到」都以此为准。
        """
        stamp = at or now_iso()
        with self.db.write() as conn:
            conn.execute(
                'UPDATE accounts SET last_checkin_at = ? WHERE id = ?',
                (stamp, account_id),
            )

    def clear_checked_in(self, account_id: str) -> None:
        """上游明确「今日未签到」时清掉错误的本地区间（例如把失败误记成已签到）。"""
        with self.db.write() as conn:
            conn.execute(
                'UPDATE accounts SET last_checkin_at = NULL WHERE id = ?',
                (account_id,),
            )

    def add_checkin_log(self, account_id: str, kind: str, status: str, message: str = '') -> int:
        """写一条 checkin_logs（kind: checkin|travel|active|keepalive；status: ok|already|failed|skipped）。"""
        safe = scrub(message or '')[:500]
        with self.db.write() as conn:
            cursor = conn.execute(
                'INSERT INTO checkin_logs (account_id, kind, status, message, created_at)'
                ' VALUES (?, ?, ?, ?, ?)',
                (account_id, kind, status, safe, now_iso()),
            )
            return int(cursor.lastrowid or 0)

    def list_checkin_logs(self, account_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        if account_id:
            rows = self.db.query(
                'SELECT id, account_id, kind, status, message, created_at FROM checkin_logs'
                ' WHERE account_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?',
                (account_id, limit),
            )
        else:
            rows = self.db.query(
                'SELECT id, account_id, kind, status, message, created_at FROM checkin_logs'
                ' ORDER BY created_at DESC, rowid DESC LIMIT ?',
                (limit,),
            )
        return [
            {
                'id': int(row['id']),
                'accountId': row['account_id'],
                'kind': row['kind'],
                'status': row['status'],
                'message': row['message'] or '',
                'createdAt': row['created_at'],
            }
            for row in rows
        ]
