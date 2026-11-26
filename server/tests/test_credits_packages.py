"""积分包明细：解析/排序/截断、迁移落库、API 字段与派生标记。

全部用 respx mock billing（不联网），不涉及任何凭据。
"""
from __future__ import annotations

import json

import httpx
import pytest
import respx

from ofa.ids import iso_after
from ofa.tencent import credits as credits_module
from ofa.tencent.credits import (
    CreditPackage,
    build_packages,
    decode_packages,
    packages_json,
)

BILLING_CN = 'https://www.codebuddy.cn/v2/billing/meter/get-user-resource'
TERMINAL = {'done', 'error', 'cancelled'}


def billing_response(accounts: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={'code': 0, 'data': {'Response': {'Accounts': accounts}}})


def cycle_package(
    *,
    remain: float,
    size: float = 100,
    end: str = '2099-01-01 00:00:00',
    name: str | None = '基础包',
    status: object = 0,
) -> dict:
    item: dict = {
        'CycleCapacitySize': size,
        'CycleCapacityRemain': remain,
        'CycleCapacityUsed': size - remain,
        'CycleEndTime': end,
    }
    if name is not None:
        item['PackageName'] = name
    if status is not None:
        item['Status'] = status
    return item


async def wait_job(client, job_id: str, timeout: float = 5.0) -> dict:
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = (await client.get(f'/api/jobs/{job_id}')).json()
        if last.get('status') in TERMINAL:
            return last
        await asyncio.sleep(0.01)
    raise AssertionError(f'任务未在 {timeout}s 内结束：{last}')


# ── 解析与排序 ───────────────────────────────────────────
def test_build_packages_filters_and_sorts_by_expiry() -> None:
    accounts = [
        cycle_package(remain=10, end='2026-12-10 00:00:00', name='晚到期'),
        cycle_package(remain=0, end='2026-12-01 00:00:00', name='零余额'),
        cycle_package(remain=-5, end='2026-12-02 00:00:00', name='负余额'),
        {'CapacitySize': 40, 'CapacityRemain': 25, 'PackageName': '无到期'},
        cycle_package(remain=30, end='2026-12-01 00:00:00', name='早到期'),
    ]
    packages = build_packages(accounts)
    assert [pkg.label for pkg in packages] == ['早到期', '晚到期', '无到期']
    assert [pkg.remaining for pkg in packages] == [30, 10, 25]
    assert packages[-1].expire_at is None


def test_build_packages_labels_and_status_values() -> None:
    accounts = [
        cycle_package(remain=1, name=None, status=None),
        {'CycleCapacitySize': 10, 'CycleCapacityRemain': 5, 'packageName': '  小写字段  ', 'status': '3'},
        {'CycleCapacitySize': 10, 'CycleCapacityRemain': 5, 'PackageName': '  ', 'Status': 'weird'},
        {'CycleCapacitySize': 10, 'CycleCapacityRemain': 5, 'Status': None},
    ]
    packages = build_packages(accounts)
    assert packages[0].label == '积分包'
    assert packages[0].status == 'unknown'  # status=None → unknown
    assert packages[1].label == '小写字段'
    assert packages[1].status == 3
    assert packages[2].label == '积分包'
    assert packages[2].status == 'weird'  # 非数字原样保留
    assert packages[3].status == 'unknown'


def test_build_packages_caps_at_100_and_keeps_earliest() -> None:
    accounts = [
        cycle_package(remain=1, end=f'2099-01-{day:02d} 00:00:00', name=f'p{day}')
        for day in range(1, 31)
    ] * 5  # 150 条
    packages = build_packages(accounts)
    assert len(packages) == 100
    # 升序截断：最晚的一批被丢掉
    assert packages[0].label == 'p1'
    assert packages[-1].expire_at is not None


def test_build_packages_skips_non_dict_items() -> None:
    assert build_packages([None, 'x', 3, {'CapacityRemain': 1}]) == (
        CreditPackage(remaining=1, capacity=0, expire_at=None, label='积分包', status='unknown'),
    )


# ── 迁移/落库/公开 DTO ──────────────────────────────────
def test_accounts_table_has_credits_packages_column(runtime) -> None:
    columns = {row['name'] for row in runtime.db.query('PRAGMA table_info(accounts)')}
    assert 'credits_packages_json' in columns
    assert runtime.db.schema_version() >= 3


def test_save_credits_persists_whitelisted_packages(runtime, seed_account) -> None:
    account = seed_account()
    packages = (
        CreditPackage(remaining=80, capacity=100, expire_at=iso_after(3600), label='包A', status=0),
        CreditPackage(remaining=20, capacity=50, expire_at=None, label='包B', status='unknown'),
    )
    runtime.store.save_credits(
        account['id'],
        remaining=100,
        capacity=150,
        soonest_expire_at=packages[0].expire_at,
        packages=packages,
    )
    raw = runtime.db.scalar(
        'SELECT credits_packages_json FROM accounts WHERE id = ?', (account['id'],)
    )
    stored = json.loads(raw)
    assert [set(item) for item in stored] == [
        {'remaining', 'capacity', 'expireAt', 'label', 'status'}
    ] * 2
    assert stored[0] == {
        'remaining': 80,
        'capacity': 100,
        'expireAt': packages[0].expire_at,
        'label': '包A',
        'status': 0,
    }

    payload = runtime.store.get_public(account['id'])
    assert payload['credits']['remaining'] == 100
    assert payload['credits']['capacity'] == 150
    assert payload['credits']['soonestExpireAt'] == packages[0].expire_at
    assert payload['credits']['packages'] == [
        {
            'remaining': 80,
            'capacity': 100,
            'expireAt': packages[0].expire_at,
            'label': '包A',
            'status': 0,
            'used': 20,
            'expiringSoon': True,
            'expired': False,
        },
        {
            'remaining': 20,
            'capacity': 50,
            'expireAt': None,
            'label': '包B',
            'status': 'unknown',
            'used': 30,
            'expiringSoon': False,
            'expired': False,
        },
    ]


def test_save_credits_defaults_packages_to_empty(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.save_credits(account['id'], remaining=1, capacity=2, soonest_expire_at=None)
    payload = runtime.store.get_public(account['id'])
    assert payload['credits']['packages'] == []


def test_successful_refresh_clears_stale_packages(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.save_credits(
        account['id'],
        remaining=5,
        capacity=10,
        soonest_expire_at=None,
        packages=(CreditPackage(5, 10, None, '旧包', 0),),
    )
    runtime.store.save_credits(account['id'], remaining=0, capacity=0, soonest_expire_at=None)
    assert runtime.store.get_public(account['id'])['credits']['packages'] == []


# ── 派生字段边界 ────────────────────────────────────────
@pytest.mark.parametrize(
    ('offset_sec', 'expired', 'expiring_soon'),
    [
        (7 * 86400, False, True),  # 刚好 7 天：仍在「即将过期」窗口内
        (7 * 86400 - 60, False, True),
        (7 * 86400 + 600, False, False),  # 超过 7 天
        (-1, True, False),  # 已过期
        (None, False, False),  # 无到期时间
    ],
)
def test_package_time_flags_boundaries(
    runtime, seed_account, offset_sec, expired: bool, expiring_soon: bool
) -> None:
    account = seed_account()
    expire_at = None if offset_sec is None else iso_after(offset_sec)
    runtime.store.save_credits(
        account['id'],
        remaining=10,
        capacity=10,
        soonest_expire_at=expire_at,
        packages=(CreditPackage(10, 10, expire_at, '边界包', 0),),
    )
    package = runtime.store.get_public(account['id'])['credits']['packages'][0]
    assert package['expired'] is expired
    assert package['expiringSoon'] is expiring_soon


def test_used_is_clamped_and_rounded(runtime, seed_account) -> None:
    account = seed_account()
    runtime.store.save_credits(
        account['id'],
        remaining=120,
        capacity=50,
        soonest_expire_at=None,
        packages=(
            CreditPackage(120, 50, None, '脏数据', 0),
            CreditPackage(12.5, 20, None, '小数', 0),
        ),
    )
    packages = runtime.store.get_public(account['id'])['credits']['packages']
    assert packages[0]['used'] == 0
    assert packages[1]['used'] == 7.5


def test_decode_packages_skips_malformed_entries() -> None:
    raw = json.dumps(
        [
            {'remaining': 10, 'capacity': 20, 'label': 'ok', 'status': 0},
            {'remaining': 'x', 'capacity': 20},
            {'remaining': 10},
            'nope',
            {'remaining': 5, 'capacity': 'bad'},
            {'remaining': 0, 'capacity': 20, 'label': 'zero'},
            {'remaining': -3, 'capacity': 20, 'label': 'negative'},
        ]
    )
    packages = decode_packages(raw)
    assert [item['label'] for item in packages] == ['ok']
    assert decode_packages('not json') == []
    assert decode_packages(None) == []


# ── API 与刷新任务 ──────────────────────────────────────
async def test_refresh_job_and_account_api_expose_packages(
    client, seed_account
) -> None:
    account = seed_account()
    accounts = [
        cycle_package(remain=80, end='2099-01-01 00:00:00', name='长期包'),
        {'CapacitySize': 40, 'CapacityRemain': 25},
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BILLING_CN).mock(return_value=billing_response(accounts))
        accepted = await client.post(f"/api/accounts/{account['id']}/credits/refresh")
        job = await wait_job(client, accepted.json()['jobId'])

    job_packages = job['result']['accounts'][0]['packages']
    assert job['result']['accounts'][0]['remaining'] == 105
    assert [item['label'] for item in job_packages] == ['长期包', '积分包']
    assert job_packages[0]['used'] == 20
    assert job_packages[1]['expireAt'] is None
    assert job_packages[1]['expiringSoon'] is False

    detail = (await client.get(f"/api/accounts/{account['id']}")).json()
    listed = (await client.get('/api/accounts')).json()['accounts'][0]
    for view in (detail, listed):
        assert view['credits']['remaining'] == 105
        assert view['credits']['capacity'] == 140
        assert [item['label'] for item in view['credits']['packages']] == ['长期包', '积分包']
        assert view['credits']['packages'][0] == {
            'remaining': 80,
            'capacity': 100,
            'expireAt': '2099-01-01T00:00:00+08:00',
            'label': '长期包',
            'status': 0,
            'used': 20,
            'expiringSoon': False,
            'expired': False,
        }


async def test_cached_refresh_still_returns_packages(client, seed_account) -> None:
    account = seed_account()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(BILLING_CN).mock(
            return_value=billing_response([cycle_package(remain=42, name='缓存包')])
        )
        first = await client.post(f"/api/accounts/{account['id']}/credits/refresh")
        await wait_job(client, first.json()['jobId'])
        second = await client.post(f"/api/accounts/{account['id']}/credits/refresh")
        job = await wait_job(client, second.json()['jobId'])

    assert route.call_count == 1
    result = job['result']['accounts'][0]
    assert result['cached'] is True
    assert result['packages'][0]['label'] == '缓存包'
    assert result['packages'][0]['remaining'] == 42


async def test_account_without_credits_keeps_null_credits(client, seed_account) -> None:
    account = seed_account()
    detail = (await client.get(f"/api/accounts/{account['id']}")).json()
    assert detail['credits'] is None


def test_packages_json_roundtrip_limits_public_fields() -> None:
    packages = (CreditPackage(7, 9, '2026-12-01T00:00:00+08:00', '包', 0),)
    raw = packages_json(packages)
    assert '"remaining": 7' in raw
    public = decode_packages(raw)
    assert set(public[0]) == {
        'remaining',
        'capacity',
        'expireAt',
        'label',
        'status',
        'used',
        'expiringSoon',
        'expired',
    }
    # 排序常量保持与任务书一致
    assert credits_module.MAX_PACKAGES == 100
    assert credits_module.EXPIRING_SOON_DAYS == 7
