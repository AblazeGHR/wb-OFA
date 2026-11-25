"""模型限额台账：`AccountPool.penalize(soft_rate, model=...)` 的留痕与 `GET /api/rate-limits`。

覆盖口径（与 `ofa/api/rate_limits.py` 顶部说明一致）：
同模型多次 429 累加与延长、不同模型/账号隔离、过期过滤、无 model 不记、
API 形状与鉴权、空态，以及「只有经网关转发的 429 才入账」的端到端链路。
"""
from __future__ import annotations

import dataclasses
import random
import threading
import time

import httpx
import respx

from gateway_helpers import CN_CHAT
from ofa.gateway.pool import AccountPool
from ofa.ids import parse_iso
from ofa.main import create_app
from tests.conftest import async_client

#: 台账条目对外的字段集合（多一个少一个都算契约破坏）。
REQUIRED_KEYS = {'model', 'resetAt', 'firstSeenAt', 'hitCount'}


class FakeClock:
    """双时钟：`now` 是池内刻度（默认 monotonic），`wall` 是 epoch 秒。"""

    def __init__(self, now: float = 1000.0, wall: float = 1_790_000_000.0) -> None:
        self.now = now
        self.wall = wall

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += seconds


def make_pool(
    runtime, clock: FakeClock | None = None, **overrides
) -> tuple[AccountPool, FakeClock]:
    """构造一个时钟可控的池（不为测试改产品代码）。"""
    fake = clock or FakeClock()
    settings = dataclasses.replace(runtime.settings, **overrides) if overrides else runtime.settings
    pool = AccountPool(
        runtime.store,
        settings,
        clock=lambda: fake.now,
        wall_clock=lambda: fake.wall,
        rng=random.Random(11),
    )
    return pool, fake


# ── 池：留痕语义 ─────────────────────────────────────────
def test_pool_records_soft_rate_model_event(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-basic-0001')
    pool, fake = make_pool(runtime)

    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=120)

    rows = pool.rate_limits()
    assert [row['accountId'] for row in rows] == [account['id']]
    assert len(rows[0]['limited']) == 1
    entry = rows[0]['limited'][0]
    assert set(entry) == REQUIRED_KEYS
    assert entry['model'] == 'glm-5.2'
    assert entry['hitCount'] == 1
    # epoch 毫秒：首次命中 = 当前墙上时刻；解冻 = 首次 + retry_after
    assert entry['firstSeenAt'] == int(fake.wall * 1000)
    assert entry['resetAt'] == int(fake.wall * 1000) + 120_000


def test_pool_soft_rate_hits_accumulate_and_extend_reset(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-accum-0001')
    pool, fake = make_pool(runtime)

    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=60)
    first = pool.rate_limits()[0]['limited'][0]
    assert first['hitCount'] == 1

    fake.advance(30)
    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=300)
    second = pool.rate_limits()[0]['limited'][0]

    assert second['hitCount'] == 2  # 命中次数累加
    assert second['resetAt'] > first['resetAt']  # 解冻时刻取最大（被延长）
    assert second['firstSeenAt'] == first['firstSeenAt']  # 首次命中取最小（不变）


def test_pool_soft_rate_without_model_is_not_recorded(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-nomodel-0001')
    pool, _fake = make_pool(runtime)

    seconds = pool.penalize(account['id'], 'soft_rate')  # 无 model：无法归因

    assert seconds > 0
    assert pool.rate_limits() == []  # 台账不留痕
    assert pool.snapshot()['cooling']  # 但账号照常冷却（台账与冷却解耦）


def test_pool_model_events_isolated_per_model(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-models-0001')
    pool, _fake = make_pool(runtime)

    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=30)
    pool.penalize(account['id'], 'soft_rate', model='kimi-k3', retry_after=600)

    limited = pool.rate_limits()[0]['limited']
    assert [entry['model'] for entry in limited] == ['glm-5.2', 'kimi-k3']  # resetAt 升序
    assert [entry['hitCount'] for entry in limited] == [1, 1]
    assert limited[0]['resetAt'] < limited[1]['resetAt']


def test_pool_model_events_isolated_per_account(runtime, seed_account) -> None:
    first = seed_account(uid='u-rl-multi-a')
    second = seed_account(uid='u-rl-multi-b')
    pool, _fake = make_pool(runtime)

    pool.penalize(second['id'], 'soft_rate', model='glm-5.2', retry_after=600)
    pool.penalize(first['id'], 'soft_rate', model='glm-5.2', retry_after=30)

    rows = pool.rate_limits()
    assert [row['accountId'] for row in rows] == sorted([first['id'], second['id']])
    for row in rows:
        assert [entry['model'] for entry in row['limited']] == ['glm-5.2']
        assert row['limited'][0]['hitCount'] == 1  # 两号各记一次，没有互相传染


def test_pool_non_soft_rate_kinds_are_not_ledger_entries(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-kinds-0001')
    pool, _fake = make_pool(runtime)

    assert pool.penalize(account['id'], 'hard_credit', model='glm-5.2') > 0
    assert pool.penalize(account['id'], 'session_dead', model='glm-5.2') > 0
    assert pool.penalize(account['id'], 'model_blocked', model='glm-5.2') > 0
    assert pool.penalize(account['id'], 'prompt_too_long', model='glm-5.2') == 0

    assert pool.rate_limits() == []  # 只有 soft_rate 才进限额台账


# ── 池：过期窗口 ─────────────────────────────────────────
def test_pool_rate_limits_drops_expired_events(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-expire-0001')
    pool, fake = make_pool(runtime)

    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=30)
    assert pool.rate_limits()

    fake.advance(61)
    assert pool.rate_limits() == []
    # 读取时顺手清理内存：台账不会越攒越大
    assert pool._states[account['id']].model_events == {}  # noqa: SLF001 - 就是在断言清理行为


def test_pool_rate_limits_keeps_only_live_models(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-mixed-0001')
    pool, fake = make_pool(runtime)

    pool.penalize(account['id'], 'soft_rate', model='fast-model', retry_after=30)  # 60s
    pool.penalize(account['id'], 'soft_rate', model='slow-model', retry_after=600)  # 1200s
    fake.advance(90)

    limited = pool.rate_limits()[0]['limited']
    assert [entry['model'] for entry in limited] == ['slow-model']  # 过期的已被过滤


def test_pool_expired_event_starts_new_window(runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-window-0001')
    pool, fake = make_pool(runtime)

    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=30)
    first_seen = pool.rate_limits()[0]['limited'][0]['firstSeenAt']

    fake.advance(600)  # 上一窗口早已解除
    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=30)

    entry = pool.rate_limits()[0]['limited'][0]
    assert entry['hitCount'] == 1  # 新窗口重新计数
    assert entry['firstSeenAt'] == int(fake.wall * 1000)
    assert entry['firstSeenAt'] > first_seen  # 不展示几天前的「首次受限」


def test_pool_rate_limits_is_thread_safe(runtime, seed_account) -> None:
    accounts = [seed_account(uid=f'u-rl-thread-{index}')['id'] for index in range(2)]
    pool, _fake = make_pool(runtime)  # 假时钟不前进：窗口不会在并发中过期
    hits_per_thread = 25
    threads_per_account = 3
    errors: list[BaseException] = []

    def worker(account_id: str) -> None:
        try:
            for _ in range(hits_per_thread):
                pool.penalize(account_id, 'soft_rate', model='glm-5.2', retry_after=300)
                pool.rate_limits()  # 读写并发不炸
        except BaseException as exc:  # noqa: BLE001 - 线程里收集异常
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(account_id,))
        for account_id in accounts
        for _ in range(threads_per_account)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors
    rows = pool.rate_limits()
    assert [row['accountId'] for row in rows] == sorted(accounts)
    counted = {
        row['accountId']: sum(entry['hitCount'] for entry in row['limited']) for row in rows
    }
    expected = threads_per_account * hits_per_thread
    assert counted == {account_id: expected for account_id in accounts}


# ── API ─────────────────────────────────────────────────
async def test_rate_limits_api_empty_state(client) -> None:
    response = await client.get('/api/rate-limits')

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {'scannedAt', 'source', 'accounts'}
    assert body['source'] == 'gateway'
    assert body['accounts'] == []  # 空态是空数组，不是 404/占位
    assert parse_iso(body['scannedAt']) is not None


async def test_rate_limits_api_reports_limited_models(client, runtime, seed_account) -> None:
    account = seed_account(uid='u-rl-api-0001', access_token='tok-rl-must-not-leak')
    pool = runtime.gateway.pool
    pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=30)  # 60s
    pool.penalize(account['id'], 'soft_rate', model='kimi-k3', retry_after=600)  # 1200s

    response = await client.get('/api/rate-limits')

    assert response.status_code == 200
    body = response.json()
    assert body['source'] == 'gateway'
    assert [row['accountId'] for row in body['accounts']] == [account['id']]
    limited = body['accounts'][0]['limited']
    assert [entry['model'] for entry in limited] == ['glm-5.2', 'kimi-k3']
    now_ms = int(time.time() * 1000)
    for entry in limited:
        assert set(entry) == REQUIRED_KEYS
        assert isinstance(entry['resetAt'], int)
        assert isinstance(entry['firstSeenAt'], int)
        assert entry['hitCount'] == 1
        assert entry['firstSeenAt'] <= now_ms < entry['resetAt']
    # 台账里不能出现任何凭据（这是接口的第一条红线）
    assert 'tok-rl-must-not-leak' not in response.text


async def test_rate_limits_api_requires_admin_token(make_app, settings) -> None:
    secured = dataclasses.replace(settings, admin_token='admin-token-rate-limits')
    app, _runtime = make_app(secured)

    async with async_client(app) as client:
        missing = await client.get('/api/rate-limits')
        assert missing.status_code == 401
        assert missing.json()['error']['code'] == 'unauthorized'

        wrong = await client.get('/api/rate-limits', headers={'Authorization': 'Bearer nope'})
        assert wrong.status_code == 401

        ok = await client.get(
            '/api/rate-limits', headers={'Authorization': 'Bearer admin-token-rate-limits'}
        )
        assert ok.status_code == 200
        assert ok.json()['accounts'] == []


async def test_rate_limits_api_rejects_non_loopback(app) -> None:
    async with async_client(app, host='10.1.2.3') as client:
        response = await client.get('/api/rate-limits')
    assert response.status_code == 401
    assert response.json()['error']['code'] == 'unauthorized'


def test_rate_limits_route_is_registered_under_api(settings) -> None:
    app = create_app(settings)
    assert '/api/rate-limits' in set(app.openapi()['paths'])


async def test_gateway_soft_rate_lands_in_ledger(client, seed_api_key, seed_account) -> None:
    """端到端：经 `/v1/chat/completions` 转发的 429 才会入账。"""
    account = seed_account(uid='u-rl-e2e-0001', access_token='tok-rl-e2e')
    seeded = seed_api_key()
    body = {'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]}

    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(
            return_value=httpx.Response(429, json={'code': 6004, 'msg': 'rate limit exceeded'})
        )
        upstream = await client.post(
            '/v1/chat/completions',
            headers={'Authorization': f'Bearer {seeded["key"]}'},
            json=body,
        )
    assert upstream.status_code == 429

    ledger = (await client.get('/api/rate-limits')).json()
    assert [row['accountId'] for row in ledger['accounts']] == [account['id']]
    entry = ledger['accounts'][0]['limited'][0]
    assert entry['model'] == 'glm-5.2'
    assert entry['hitCount'] == 1
    assert entry['resetAt'] > int(time.time() * 1000)
