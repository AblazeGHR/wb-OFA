"""One-off legacy account import for OFA.

Reads the old wb-switch and workbuddy-manager stores **read-only**, dedupes by
(variant, uid), keeps the token record with the later access-token expiry, and
optionally writes the result into the OFA account store (DPAPI-encrypted).

The new service never reads the legacy stores at runtime; this script is the
explicit, one-time migration path.

Usage:
    python scripts/import_legacy_accounts.py            # dry-run
    python scripts/import_legacy_accounts.py --apply    # write into OFA DB
    python scripts/import_legacy_accounts.py --apply --source wb-switch
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import pathlib
import sys
from typing import Any

# Make `server/` importable when run from the repo root.
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'server'))

from ofa.accounts.store import AccountStore  # noqa: E402
from ofa.config import Settings  # noqa: E402
from ofa.db import Database  # noqa: E402
from ofa.security.redact import mask_uid  # noqa: E402


def _iso_from_epoch(raw: Any) -> str | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    if value > 1e11:
        value /= 1000.0
    return dt.datetime.fromtimestamp(value).astimezone().isoformat(timespec='seconds')


def _variant_from_domain(domain: str) -> str:
    return 'ai' if 'workbuddy.ai' in (domain or '') else 'cn'


def _record(
    *,
    variant: str,
    uid: str,
    nickname: str,
    enterprise_id: str,
    access_token: str,
    refresh_token: str,
    expires_at: str | None,
    refresh_expires_at: str | None,
    domain: str,
    raw: dict[str, Any],
    source: str,
) -> dict[str, Any]:
    return {
        'variant': variant,
        'uid': uid,
        'nickname': nickname,
        'enterprise_id': enterprise_id,
        'access_token': access_token,
        'refresh_token': refresh_token,
        'expires_at': expires_at,
        'refresh_expires_at': refresh_expires_at,
        'domain': domain,
        'raw': raw,
        'source': source,
    }


def load_wb_switch() -> list[dict[str, Any]]:
    path = pathlib.Path.home() / '.wb-switch' / 'accounts.json'
    if not path.is_file():
        return []
    rows = json.loads(path.read_text('utf-8'))
    out: list[dict[str, Any]] = []
    for row in rows:
        variant = str(row.get('variant') or 'cn')
        uid = str(row.get('uid') or '')
        if not uid:
            continue
        out.append(
            _record(
                variant=variant,
                uid=uid,
                nickname=str(row.get('nickname') or ''),
                enterprise_id=str(row.get('enterpriseId') or ''),
                access_token=str(row.get('access_token') or ''),
                refresh_token=str(row.get('refresh_token') or ''),
                expires_at=_iso_from_epoch(row.get('expiresAt')),
                refresh_expires_at=_iso_from_epoch(row.get('refreshExpiresAt')),
                domain=str(row.get('domain') or ''),
                raw=row,
                source='wb-switch',
            )
        )
    return out


def load_manager() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(glob.glob(str(ROOT.parent / 'workbuddy-manager' / 'upstream' / 'auths' / '*.json'))):
        try:
            payload = json.loads(pathlib.Path(path).read_text('utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        auth = payload.get('auth') or {}
        account = payload.get('account') or {}
        uid = str(account.get('uid') or '')
        if not uid:
            continue
        domain = str(auth.get('domain') or '')
        out.append(
            _record(
                variant=_variant_from_domain(domain),
                uid=uid,
                nickname=str(account.get('nickname') or ''),
                enterprise_id=str(account.get('enterpriseId') or ''),
                access_token=str(auth.get('accessToken') or ''),
                refresh_token=str(auth.get('refreshToken') or ''),
                expires_at=_iso_from_epoch(auth.get('expiresAt')),
                refresh_expires_at=None,
                domain=domain,
                raw=payload,
                source='manager',
            )
        )
    return out


def pick_best(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        if not record['access_token']:
            continue
        key = (record['variant'], record['uid'])
        current = best.get(key)
        if current is None:
            best[key] = record
            continue
        # Prefer later access-token expiry; tie-break on refresh expiry.
        if (record['expires_at'] or '', record['refresh_expires_at'] or '') > (
            current['expires_at'] or '',
            current['refresh_expires_at'] or '',
        ):
            best[key] = record
    return list(best.values())


def main() -> int:
    parser = argparse.ArgumentParser(description='Import legacy CodeBuddy accounts into OFA')
    parser.add_argument('--apply', action='store_true', help='write into the OFA database')
    parser.add_argument(
        '--source',
        choices=('auto', 'wb-switch', 'manager'),
        default='auto',
        help='legacy source to read (default: merge both, keep freshest token)',
    )
    args = parser.parse_args()

    records: list[dict[str, Any]] = []
    if args.source in ('auto', 'wb-switch'):
        records += load_wb_switch()
    if args.source in ('auto', 'manager'):
        records += load_manager()
    chosen = pick_best(records)

    settings = Settings.from_env()
    print(f'OFA data dir: {settings.data_dir}')
    print(f'legacy records: {len(records)}  unique accounts: {len(chosen)}')
    for row in chosen:
        print(
            f"  {row['variant']:<2}  {(row['nickname'] or '-')[:14]:<14}  "
            f"{mask_uid(row['uid']):<11}  exp {row['expires_at'] or '-':<25}  from {row['source']}"
        )

    if not args.apply:
        print('dry-run only; add --apply to write')
        return 0

    settings.ensure_dirs()
    db = Database(settings.db_path, settings.migrations_dir)
    db.migrate()
    store = AccountStore(db, settings)
    for row in chosen:
        secrets = {
            'access_token': row['access_token'],
            'refresh_token': row['refresh_token'],
            'expires_at': row['expires_at'],
            'domain': row['domain'],
            'uid': row['uid'],
            'enterprise_id': row['enterprise_id'],
            'raw': row['raw'],
        }
        account = store.upsert_login(
            variant=row['variant'],
            uid=row['uid'],
            nickname=row['nickname'],
            enterprise_id=row['enterprise_id'],
            token_expires_at=row['expires_at'],
            secrets=secrets,
        )
        print(f"  imported {account['id']}  {account['variant']}  {account['nickname']}  {account['uidMasked']}")
    print(f'done; accounts in OFA: {store.count()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
