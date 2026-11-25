"""SQLite 连接、迁移与事务助手。

约定（docs/DB_SCHEMA.md）：
- 文件 `data/ofa.db`，WAL 模式；
- `schema_version` 表 + 顺序 SQL 迁移，启动时自动执行，失败回滚，禁止破坏性迁移；
- 所有时间由应用层写成 ISO 8601 字符串。

单用户本机服务，用**一条共享连接**（`check_same_thread=False`）+ 可重入锁：
读路径因此没有额外连接开销（`GET /api/accounts` 的性能预算依赖这一点），
写路径全部通过 `write()` 串行化，避免 `database is locked` 抖动。
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence


def _strip_sql_comments(text: str) -> str:
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('--'):
            continue
        lines.append(line)
    return '\n'.join(lines)


def split_sql(text: str) -> list[str]:
    """把迁移脚本拆成单条语句（脚本内无字符串分号，按 `;` 切分足够）。"""
    body = _strip_sql_comments(text)
    return [stmt.strip() for stmt in body.split(';') if stmt.strip()]


class Database:
    """SQLite 封装：惰性连接、WAL、row_factory、事务助手、迁移。"""

    def __init__(self, path: Path | str, migrations_dir: Path | str | None = None) -> None:
        self._path = Path(path)
        self._migrations_dir = Path(migrations_dir) if migrations_dir else None
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._tx_depth = 0

    # ── 连接 ─────────────────────────────────────────────
    @property
    def path(self) -> Path:
        return self._path

    @property
    def conn(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                self._conn = self._connect()
            return self._conn

    def _connect(self) -> sqlite3.Connection:
        if str(self._path) != ':memory:':
            self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._path), check_same_thread=False, isolation_level=None, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute('PRAGMA synchronous=NORMAL')
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
                self._tx_depth = 0

    # ── 事务 ─────────────────────────────────────────────
    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """写事务（BEGIN IMMEDIATE / COMMIT / ROLLBACK），可重入。"""
        with self._lock:
            conn = self.conn
            outermost = self._tx_depth == 0
            if outermost:
                conn.execute('BEGIN IMMEDIATE')
            self._tx_depth += 1
            try:
                yield conn
            except BaseException:
                self._tx_depth -= 1
                if outermost:
                    conn.execute('ROLLBACK')
                raise
            else:
                self._tx_depth -= 1
                if outermost:
                    conn.execute('COMMIT')

    # ── 查询 ─────────────────────────────────────────────
    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, tuple(params))

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.executemany(sql, rows)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, tuple(params)).fetchall())

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchone()

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    # ── 迁移 ─────────────────────────────────────────────
    def schema_version(self) -> int:
        has_table = self.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        )
        if has_table is None:
            return 0
        value = self.scalar('SELECT MAX(version) FROM schema_version')
        return int(value or 0)

    def pending_migrations(self) -> list[tuple[int, Path]]:
        if self._migrations_dir is None or not self._migrations_dir.is_dir():
            return []
        found: list[tuple[int, Path]] = []
        for path in sorted(self._migrations_dir.glob('*.sql')):
            head = path.name.split('_', 1)[0]
            try:
                version = int(head)
            except ValueError:
                continue
            found.append((version, path))
        found.sort(key=lambda item: item[0])
        return found

    def migrate(self) -> int:
        """按编号顺序执行未应用的迁移，每个迁移一个事务。返回最终版本号。"""
        with self.write() as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS schema_version ('
                ' version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)'
            )
        current = self.schema_version()
        for version, path in self.pending_migrations():
            if version <= current:
                continue
            statements = split_sql(path.read_text(encoding='utf-8'))
            with self.write() as conn:
                for stmt in statements:
                    conn.execute(stmt)
                conn.execute(
                    'INSERT INTO schema_version (version, applied_at) VALUES (?, ?)',
                    (version, _now_iso()),
                )
            current = version
        return current

    # ── 便捷 ─────────────────────────────────────────────
    def table_names(self) -> list[str]:
        rows = self.query("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        return [row[0] for row in rows]


def _now_iso() -> str:
    # 延迟导入避免环状依赖（ids 是纯工具模块，无副作用）
    from .ids import now_iso

    return now_iso()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return None if row is None else {key: row[key] for key in row.keys()}
