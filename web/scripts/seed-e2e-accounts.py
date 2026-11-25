"""给本地 e2e 数据库注入三种积分状态的样例账号。

用途：真实后端下没有扫码登录时，也能验证「credits 为 null / stale / error」三种展示。
只写 `accounts` 表，不写 `account_secrets`：因此对这些账号执行签到/刷新会走失败路径，
正好用于验证 job 报错与任务记录。

用法（在仓库根目录）：
    D:/project/wb-OFA-wt-web/server/.venv/Scripts/python.exe web/scripts/seed-e2e-accounts.py
    ... --db .data-e2e/ofa.db --reset

注意：仅用于 `.data-e2e` 这类临时数据目录，不要指向真实账号库。
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
from pathlib import Path

E2E_IDS = ('acc_e2e_null', 'acc_e2e_stale', 'acc_e2e_error')


def build_rows(now: dt.datetime) -> list[tuple]:
    def iso(minutes_ago: float = 0, days_ahead: int = 0) -> str:
        stamp = now - dt.timedelta(minutes=minutes_ago) + dt.timedelta(days=days_ahead)
        return stamp.isoformat(timespec='seconds')

    return [
        # 从未查询过积分：API 返回 credits=null → UI 显示「未查询」
        ('acc_e2e_null', 'cn', 'E2E 空积分', 'e2e-null', 'u***0001', None, 'active',
         iso(days_ahead=7), None, None, None, None, None, None, iso(minutes_ago=5), iso(minutes_ago=5)),
        # 1 小时前刷新：stale=true → UI 显示「已过期 · 1 小时前」
        ('acc_e2e_stale', 'cn', 'E2E 过期', 'e2e-stale', 'u***0002', None, 'active',
         iso(days_ahead=5), iso(minutes_ago=360), 900, 1000, iso(days_ahead=3), iso(minutes_ago=60),
         None, iso(minutes_ago=120), iso(minutes_ago=60)),
        # 刚刚刷新但保留 error → UI 显示「更新失败 · N 秒前」
        ('acc_e2e_error', 'ai', 'E2E 报错', 'e2e-error', 'u***0003', None, 'active',
         iso(days_ahead=3), None, 120, 500, None, iso(minutes_ago=0.5),
         'upstream_timeout: 上游超时', iso(minutes_ago=90), iso(minutes_ago=0.5)),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description='注入 e2e 样例账号（仅限临时数据目录）')
    parser.add_argument('--db', default='.data-e2e/ofa.db', help='sqlite 文件路径')
    parser.add_argument('--reset', action='store_true', help='先删除已注入的同名账号')
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        raise SystemExit(f'找不到数据库：{db_path}（先启动一次 ofa serve 让迁移建库）')
    if 'e2e' not in str(db_path).lower():
        raise SystemExit(f'拒绝在非 e2e 数据目录写样例：{db_path}')

    conn = sqlite3.connect(db_path)
    try:
        if args.reset:
            conn.executemany('DELETE FROM accounts WHERE id = ?', [(item,) for item in E2E_IDS])
        conn.executemany(
            'INSERT OR REPLACE INTO accounts (id, variant, nickname, uid_hash, uid_masked,'
            ' enterprise_id, status, token_expires_at, last_checkin_at, credits_remaining,'
            ' credits_capacity, credits_soonest_expire_at, credits_updated_at, credits_error,'
            ' created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            build_rows(dt.datetime.now().astimezone()),
        )
        conn.commit()
        total = conn.execute('SELECT COUNT(*) FROM accounts').fetchone()[0]
    finally:
        conn.close()

    print(f'已注入 {len(E2E_IDS)} 个样例账号，当前账号数：{total}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
