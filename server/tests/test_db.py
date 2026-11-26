"""SQLite 封装：迁移、WAL、事务、表结构。"""
from __future__ import annotations

import sqlite3

import pytest

from ofa.config import PACKAGE_ROOT
from ofa.db import Database, split_sql

MIGRATIONS = PACKAGE_ROOT / 'migrations'

EXPECTED_TABLES = {
    'accounts',
    'account_secrets',
    'login_flows',
    'jobs',
    'credit_snapshots',
    'credit_events',
    'checkin_logs',
    'api_keys',
    'api_key_ips',
    'request_logs',
    'usage_daily',
    'usage_hourly',
    'settings',
    'audit_logs',
    'session_links',
    'session_link_copies',
    'scheduler_runs',
    'schema_version',
}

SCHEMA_VERSION = 4


def make_db(tmp_path) -> Database:
    db = Database(tmp_path / 'ofa.db', MIGRATIONS)
    db.migrate()
    return db


def test_migration_sets_version_and_creates_expected_tables(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        assert db.schema_version() == SCHEMA_VERSION
        tables = set(db.table_names())
        assert EXPECTED_TABLES <= tables
        # 只建文档与迁移里明确写出的表
        assert tables - EXPECTED_TABLES <= {'sqlite_sequence'}
    finally:
        db.close()


def test_migration_is_idempotent(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        before = db.scalar('SELECT COUNT(*) FROM schema_version')
        assert db.migrate() == SCHEMA_VERSION
        assert db.scalar('SELECT COUNT(*) FROM schema_version') == before
    finally:
        db.close()


def test_accounts_have_credits_packages_column(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        columns = {row['name'] for row in db.query('PRAGMA table_info(accounts)')}
        assert 'credits_packages_json' in columns
    finally:
        db.close()


def test_wal_mode_and_foreign_keys(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        assert str(db.scalar('PRAGMA journal_mode')).lower() == 'wal'
        assert int(db.scalar('PRAGMA foreign_keys')) == 1
    finally:
        db.close()


def test_foreign_key_cascade_deletes_secrets(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        with db.write() as conn:
            conn.execute(
                "INSERT INTO accounts (id, variant, uid_hash, created_at, updated_at)"
                " VALUES ('acc_1', 'cn', 'hash', 'now', 'now')"
            )
            conn.execute(
                "INSERT INTO account_secrets (account_id, cipher, format, updated_at)"
                " VALUES ('acc_1', X'00', 'json-v1', 'now')"
            )
        with db.write() as conn:
            conn.execute("DELETE FROM accounts WHERE id = 'acc_1'")
        assert db.scalar('SELECT COUNT(*) FROM account_secrets') == 0
    finally:
        db.close()


def test_write_rolls_back_on_error(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        with pytest.raises(RuntimeError):
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO audit_logs (action, created_at) VALUES ('temp', 'now')"
                )
                raise RuntimeError('boom')
        assert db.scalar("SELECT COUNT(*) FROM audit_logs WHERE action = 'temp'") == 0
    finally:
        db.close()


def test_nested_write_shares_one_transaction(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        with db.write() as outer:
            outer.execute("INSERT INTO audit_logs (action, created_at) VALUES ('outer', 'now')")
            with db.write() as inner:
                inner.execute("INSERT INTO audit_logs (action, created_at) VALUES ('inner', 'now')")
                assert db.scalar("SELECT COUNT(*) FROM audit_logs WHERE action IN ('outer','inner')") == 2
        assert db.scalar("SELECT COUNT(*) FROM audit_logs WHERE action IN ('outer','inner')") == 2
    finally:
        db.close()


def test_settings_row_survives_reopen(tmp_path) -> None:
    db = make_db(tmp_path)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES ('k', '{\"v\":1}', 'now')"
        )
    db.close()
    reopened = Database(tmp_path / 'ofa.db', MIGRATIONS)
    reopened.migrate()
    try:
        assert reopened.scalar("SELECT value_json FROM settings WHERE key = 'k'") == '{"v":1}'
    finally:
        reopened.close()


def test_split_sql_ignores_comments() -> None:
    statements = split_sql('-- comment\nCREATE TABLE a (x TEXT);\n-- another\nCREATE INDEX i ON a(x);')
    assert len(statements) == 2
    assert statements[0].startswith('CREATE TABLE a')
    assert statements[1].startswith('CREATE INDEX i')


def test_missing_account_raises_integrity_error(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO account_secrets (account_id, cipher, format, updated_at)"
                    " VALUES ('acc_missing', X'00', 'json-v1', 'now')"
                )
    finally:
        db.close()


def test_session_link_copies_cascade_on_delete(tmp_path) -> None:
    db = make_db(tmp_path)
    try:
        with db.write() as conn:
            conn.execute(
                "INSERT INTO session_links (id, client, source_account_id, source_session_id,"
                " title, created_at, updated_at)"
                " VALUES ('link_1', 'workbuddy', 'acc_a', 's1', 't', 'now', 'now')"
            )
            conn.execute(
                "INSERT INTO session_link_copies (link_id, account_id, session_id, status, updated_at)"
                " VALUES ('link_1', 'acc_b', 's1-copy', 'pending', 'now')"
            )
        with db.write() as conn:
            conn.execute("DELETE FROM session_links WHERE id = 'link_1'")
        assert db.scalar('SELECT COUNT(*) FROM session_link_copies') == 0
    finally:
        db.close()
