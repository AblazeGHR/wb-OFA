"""账号库：唯一键、加密凭据、DTO、积分落库、审计。"""
from __future__ import annotations

import hashlib

from ofa.ids import iso_after, now_iso
from ofa.accounts.store import uid_hash


def test_upsert_creates_then_updates_same_account(runtime, seed_account) -> None:
    first = seed_account()
    second = seed_account(nickname='Renamed')
    assert first['id'] == second['id']
    assert second['nickname'] == 'Renamed'
    assert runtime.store.count() == 1


def test_same_uid_different_variant_are_separate_accounts(runtime, seed_account) -> None:
    seed_account(uid='u-99999999', variant='cn')
    seed_account(uid='u-99999999', variant='ai')
    assert runtime.store.count() == 2


def test_uid_hash_matches_schema_definition() -> None:
    assert uid_hash('cn', 'u-1') == hashlib.sha256(b'cn:u-1').hexdigest()


def test_secrets_are_encrypted_and_only_uid_hash_is_stored(runtime, seed_account) -> None:
    account = seed_account(access_token='tok-plaintext-123456')
    row = runtime.db.query_one('SELECT uid_hash FROM accounts WHERE id = ?', (account['id'],))
    assert row['uid_hash'] == uid_hash('cn', 'u-12345678')
    secret_row = runtime.db.query_one(
        'SELECT cipher, format FROM account_secrets WHERE account_id = ?', (account['id'],)
    )
    assert secret_row['format'] == 'json-v1'
    assert b'tok-plaintext-123456' not in bytes(secret_row['cipher'])
    assert runtime.store.get_secrets(account['id'])['access_token'] == 'tok-plaintext-123456'


def test_public_dto_has_no_secret_fields(runtime, seed_account) -> None:
    account = seed_account()
    payload = runtime.store.get_public(account['id'])
    assert payload is not None
    forbidden = {'accessToken', 'access_token', 'refreshToken', 'refresh_token', 'uid', 'token', 'cipher'}
    assert forbidden.isdisjoint(payload.keys())
    assert payload['uidMasked'] == 'u***5678'
    assert payload['credits'] is None


def test_delete_removes_account_and_secrets(runtime, seed_account) -> None:
    account = seed_account()
    assert runtime.store.delete(account['id']) is True
    assert runtime.store.count() == 0
    assert runtime.db.scalar('SELECT COUNT(*) FROM account_secrets') == 0
    assert runtime.store.delete(account['id']) is False


def test_login_writes_audit_log(runtime, seed_account) -> None:
    seed_account()
    rows = runtime.db.query("SELECT action FROM audit_logs")
    assert [row['action'] for row in rows] == ['account.login.create']


def test_save_credits_updates_snapshot_and_event(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.save_credits(account['id'], remaining=100, capacity=200, soonest_expire_at=None)
    runtime.store.save_credits(
        account['id'], remaining=160, capacity=200, soonest_expire_at='2026-12-03T00:00:00+08:00'
    )
    payload = runtime.store.get_public(account['id'])
    assert payload['credits']['remaining'] == 160
    assert payload['credits']['capacity'] == 200
    assert payload['credits']['soonestExpireAt'] == '2026-12-03T00:00:00+08:00'
    assert payload['credits']['stale'] is False
    assert payload['credits']['error'] is None
    assert runtime.db.scalar('SELECT COUNT(*) FROM credit_snapshots') == 2
    event = runtime.db.query_one('SELECT delta, before, after FROM credit_events')
    assert (event['delta'], event['before'], event['after']) == (60, 100, 160)


def test_credits_error_keeps_previous_values(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.save_credits(account['id'], remaining=500, capacity=1000, soonest_expire_at=None)
    runtime.store.save_credits_error(account['id'], '查询失败 code=10085')
    payload = runtime.store.get_public(account['id'])
    assert payload['credits']['remaining'] == 500
    assert payload['credits']['error'] == '查询失败 code=10085'
    assert payload['credits']['updatedAt'] is not None


def test_credits_stale_after_five_minutes(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.save_credits(account['id'], remaining=1, capacity=2, soonest_expire_at=None)
    with runtime.db.write() as conn:
        conn.execute(
            'UPDATE accounts SET credits_updated_at = ? WHERE id = ?',
            (iso_after(-301), account['id']),
        )
    payload = runtime.store.get_public(account['id'])
    assert payload['credits']['stale'] is True


def test_credits_null_when_never_queried(runtime, seed_account) -> None:
    account = seed_account()
    assert runtime.store.get_public(account['id'])['credits'] is None


def test_list_public_is_sorted_by_created_at(runtime, seed_account) -> None:
    first = seed_account(uid='u-11111111')
    second = seed_account(uid='u-22222222')
    ids = [item['id'] for item in runtime.store.list_public()]
    assert ids == [first['id'], second['id']]


def test_set_status_and_token_expiry(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.set_status(account['id'], 'need_relogin')
    runtime.store.update_token_expiry(account['id'], '2026-12-01T00:00:00+08:00')
    payload = runtime.store.get_public(account['id'])
    assert payload['status'] == 'need_relogin'
    assert payload['tokenExpiresAt'] == '2026-12-01T00:00:00+08:00'
    assert payload['updatedAt'] == runtime.store.get_public(account['id'])['updatedAt']
    assert now_iso()[:10] == payload['createdAt'][:10]
