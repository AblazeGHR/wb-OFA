"""自动轮换选择器：四态、并列、零余额、need_relogin、无候选（纯函数）。"""
from __future__ import annotations

import pytest

from ofa.accounts.rotate import select_candidate


def acc(
    account_id: str,
    remaining: float | int | None,
    soonest: str | None = None,
    *,
    status: str = 'active',
    created: str = '2026-01-01T00:00:00+08:00',
    variant: str = 'cn',
) -> dict:
    credits = None
    if remaining is not None:
        credits = {
            'remaining': remaining,
            'capacity': 1000,
            'soonestExpireAt': soonest,
            'updatedAt': '2026-01-01T00:00:00+08:00',
            'stale': False,
            'error': None,
        }
    return {
        'id': account_id,
        'variant': variant,
        'nickname': account_id,
        'uidMasked': 'u***0000',
        'status': status,
        'tokenExpiresAt': None,
        'credits': credits,
        'lastCheckinAt': None,
        'createdAt': created,
        'updatedAt': created,
    }


def test_soonest_picks_earliest_expiry() -> None:
    accounts = [
        acc('a', 100, '2026-12-10T00:00:00+08:00'),
        acc('b', 50, '2026-12-03T00:00:00+08:00'),
        acc('c', 900, '2026-12-20T00:00:00+08:00'),
    ]
    result = select_candidate(accounts, 'soonest')
    assert result['ok'] is True
    assert result['account']['id'] == 'b'
    assert result['candidates'] == 3


def test_richest_picks_largest_remaining() -> None:
    accounts = [
        acc('a', 100, '2026-12-10T00:00:00+08:00'),
        acc('b', 900, '2026-12-20T00:00:00+08:00'),
        acc('c', 50, '2026-12-03T00:00:00+08:00'),
    ]
    result = select_candidate(accounts, 'richest')
    assert result['account']['id'] == 'b'


def test_zero_balance_and_missing_expiry_are_excluded() -> None:
    accounts = [
        acc('zero', 0, '2026-12-01T00:00:00+08:00'),
        acc('no-expiry', 500, None),
        acc('ok', 10, '2026-12-05T00:00:00+08:00'),
    ]
    soonest = select_candidate(accounts, 'soonest')
    assert soonest['account']['id'] == 'ok'
    richest = select_candidate(accounts, 'richest')
    assert richest['account']['id'] == 'no-expiry'  # richest 不要求到期时间，但要求有余额


def test_all_zero_balance_is_no_candidate() -> None:
    result = select_candidate([acc('a', 0), acc('b', 0)], 'soonest')
    assert result['ok'] is False
    assert result['code'] == 'no_candidate'
    assert result['details']['considered'] == 2


@pytest.mark.parametrize('status', ['need_relogin', 'disabled', 'expired'])
def test_non_active_statuses_are_excluded(status: str) -> None:
    accounts = [acc('a', 999, '2026-12-01T00:00:00+08:00', status=status)]
    result = select_candidate(accounts, 'soonest')
    assert result['ok'] is False
    assert result['code'] == 'no_candidate'


def test_need_relogin_is_excluded_even_with_balance() -> None:
    accounts = [
        acc('bad', 999, '2026-12-01T00:00:00+08:00', status='need_relogin'),
        acc('good', 1, '2026-12-02T00:00:00+08:00'),
    ]
    result = select_candidate(accounts, 'richest')
    assert result['account']['id'] == 'good'


def test_tie_breaks_on_earlier_created_at() -> None:
    accounts = [
        acc('late', 100, '2026-12-01T00:00:00+08:00', created='2026-02-01T00:00:00+08:00'),
        acc('early', 100, '2026-12-01T00:00:00+08:00', created='2026-01-01T00:00:00+08:00'),
    ]
    assert select_candidate(accounts, 'soonest')['account']['id'] == 'early'
    assert select_candidate(accounts, 'richest')['account']['id'] == 'early'


def test_no_candidate_is_structured() -> None:
    result = select_candidate([acc('a', None)], 'richest')
    assert result == {
        'ok': False,
        'code': 'no_candidate',
        'message': '没有可用候选账号（需 active 且积分 > 0）',
        'details': {'strategy': 'richest', 'considered': 1},
    }


def test_unknown_strategy_raises() -> None:
    with pytest.raises(ValueError):
        select_candidate([acc('a', 1)], 'cheapest')
