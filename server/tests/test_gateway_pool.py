"""账号池：选号、冷却、粘性、并发上限、线程安全。

纯内存逻辑 + 真实 `AccountStore`（不涉及 HTTP），因此可以直接构造场景。
"""
from __future__ import annotations

import random
import threading
import time

import pytest

from ofa.gateway import pool as gateway_pool
from ofa.gateway.pool import AccountPool, NoAccountAvailable


def make_pool(runtime, **settings_overrides) -> AccountPool:
    settings = runtime.settings
    if settings_overrides:
        from dataclasses import replace

        settings = replace(settings, **settings_overrides)
    return AccountPool(runtime.store, settings)


def test_pool_skips_disabled_and_expired(runtime, seed_account) -> None:
    active = seed_account(uid='u-active-0001')
    disabled = seed_account(uid='u-disabled-0002')
    expired = seed_account(uid='u-expired-0003')
    runtime.store.set_status(disabled['id'], 'disabled')
    runtime.store.set_status(expired['id'], 'expired')

    pool = make_pool(runtime)
    picks = set()
    for _ in range(12):
        selection = pool.acquire()
        picks.add(selection.account_id)
        pool.release(selection.account_id)
    assert picks == {active['id']}


def test_pool_respects_variant_limit(runtime, seed_account) -> None:
    cn = seed_account(uid='u-cn-0001', variant='cn')
    ai = seed_account(uid='u-ai-0002', variant='ai')
    pool = make_pool(runtime)
    assert pool.acquire(variant='ai').account_id == ai['id']
    assert pool.acquire(variant='cn').account_id == cn['id']
    with pytest.raises(NoAccountAvailable):
        pool.acquire(variant='ai', exclude=[ai['id']])


def test_pool_sticky_session_reuses_account(runtime, seed_account) -> None:
    seed_account(uid='u-sticky-0001', variant='cn')
    seed_account(uid='u-sticky-0002', variant='cn')
    pool = make_pool(runtime, gateway_sticky_ttl_sec=120)
    chosen = pool.acquire(session_key='sess-1')
    pool.release(chosen.account_id)
    assert chosen.reason == gateway_pool.REASON_WEIGHTED
    for _ in range(6):
        again = pool.acquire(session_key='sess-1')
        pool.release(again.account_id)
        assert again.account_id == chosen.account_id
        assert again.reason == gateway_pool.REASON_STICKY
    assert pool.snapshot()['sticky'] == 1


def test_pool_sticky_expires(runtime, seed_account) -> None:
    seed_account(uid='u-sticky-0001')
    seed_account(uid='u-sticky-0002')
    now = {'value': 1000.0}
    from dataclasses import replace

    pool = AccountPool(
        runtime.store,
        replace(runtime.settings, gateway_sticky_ttl_sec=10),
        clock=lambda: now['value'],
        rng=random.Random(1),
    )
    first = pool.acquire(session_key='sess-x')
    pool.release(first.account_id)
    now['value'] += 11
    # 过期后不再强制粘性：权重抽签重新参与
    second = pool.acquire(session_key='sess-x')
    pool.release(second.account_id)
    assert second.reason == gateway_pool.REASON_WEIGHTED


def test_pool_soft_rate_cooldown_skips_account(runtime, seed_account) -> None:
    one = seed_account(uid='u-cool-0001')
    two = seed_account(uid='u-cool-0002')
    pool = make_pool(runtime)
    pool.penalize(one['id'], 'soft_rate', retry_after=5)
    for _ in range(6):
        selection = pool.acquire()
        pool.release(selection.account_id)
        assert selection.account_id == two['id']
    # 冷却中的账号不出现在候选里，但全冷却时兜底仍会选它
    pool.penalize(two['id'], 'soft_rate')
    fallback = pool.acquire()
    assert fallback.reason == gateway_pool.REASON_FALLBACK
    assert fallback.account_id in {one['id'], two['id']}


def test_pool_cooldown_fallback_prefers_earliest_expiry(runtime, seed_account) -> None:
    one = seed_account(uid='u-fb-0001')
    two = seed_account(uid='u-fb-0002')
    now = {'value': 100.0}
    from dataclasses import replace

    pool = AccountPool(runtime.store, replace(runtime.settings), clock=lambda: now['value'])
    pool.penalize(one['id'], 'hard_credit')  # 3600s
    pool.penalize(two['id'], 'soft_rate')  # 60s
    selection = pool.acquire()
    assert selection.reason == gateway_pool.REASON_FALLBACK
    assert selection.account_id == two['id']


def test_pool_inflight_cap(runtime, seed_account) -> None:
    one = seed_account(uid='u-inflight-0001')
    pool = make_pool(runtime, gateway_max_inflight=1)
    first = pool.acquire()
    assert first.account_id == one['id']
    with pytest.raises(NoAccountAvailable):
        pool.acquire()
    pool.release(one['id'])
    assert pool.acquire().account_id == one['id']


def test_pool_prefers_account_with_more_credits(runtime, seed_account) -> None:
    rich = seed_account(uid='u-credit-0001')
    poor = seed_account(uid='u-credit-0002')
    runtime.db.execute('UPDATE accounts SET credits_remaining = ? WHERE id = ?', (10, poor['id']))
    runtime.db.execute('UPDATE accounts SET credits_remaining = ? WHERE id = ?', (1000, rich['id']))
    pool = make_pool(runtime)
    counts = {rich['id']: 0, poor['id']: 0}
    for _ in range(200):
        selection = pool.acquire()
        counts[selection.account_id] += 1
        pool.release(selection.account_id)
    assert counts[rich['id']] > counts[poor['id']] * 3


def test_pool_records_selection_reason(runtime, seed_account) -> None:
    seed_account(uid='u-reason-0001')
    pool = make_pool(runtime)
    selection = pool.acquire(session_key='sess-r')
    assert selection.reason in (gateway_pool.REASON_WEIGHTED, gateway_pool.REASON_STICKY)
    recent = pool.last_selections()
    assert recent and recent[-1]['accountId'] == selection.account_id
    assert recent[-1]['reason'] == selection.reason
    snapshot = pool.snapshot()
    assert snapshot['accounts'] == 1


def test_pool_penalize_session_dead_marks_need_relogin(runtime, seed_account) -> None:
    account = seed_account(uid='u-dead-0001')
    pool = make_pool(runtime)
    pool.penalize(account['id'], 'session_dead', status='need_relogin')
    row = runtime.store.get_row(account['id'])
    assert row['status'] == 'need_relogin'
    with pytest.raises(NoAccountAvailable):
        pool.acquire()


def test_pool_penalize_ignores_request_level_errors(runtime, seed_account) -> None:
    account = seed_account(uid='u-req-0001')
    pool = make_pool(runtime)
    seconds = pool.penalize(account['id'], 'prompt_too_long', model='glm-5.2')
    assert seconds == 0.0
    assert pool.acquire().account_id == account['id']


def test_pool_model_cooldown_skips_only_that_model(runtime, seed_account) -> None:
    account = seed_account(uid='u-model-0001')
    pool = make_pool(runtime)
    pool.penalize(account['id'], 'model_blocked', model='glm-5.2')
    pool.release(account['id'])
    with pytest.raises(NoAccountAvailable):
        pool.acquire(model='glm-5.2')
    # 换模型仍可选（模型级冷却只挡那一个模型）
    assert pool.acquire(model='kimi-k3').account_id == account['id']


def test_pool_is_thread_safe(runtime, seed_account) -> None:
    ids = [seed_account(uid=f'u-thread-000{i}')['id'] for i in range(3)]
    pool = make_pool(runtime, gateway_max_inflight=2)
    errors: list[BaseException] = []
    peak = {'value': 0}
    lock = threading.Lock()

    def worker() -> None:
        try:
            for _ in range(40):
                selection = pool.acquire()
                with lock:
                    peak['value'] = max(peak['value'], len(pool.snapshot()['inflight']))
                time.sleep(0)
                pool.release(selection.account_id)
        except BaseException as exc:  # noqa: BLE001 - 线程里收集异常
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    inflight = pool.snapshot()['inflight']
    assert all(count <= 2 for count in inflight.values())
    assert set(inflight).issubset(set(ids))
    assert peak['value'] <= 3
