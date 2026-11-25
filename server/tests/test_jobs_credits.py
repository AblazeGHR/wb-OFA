"""积分刷新与任务：202/jobId、去重、60s 缓存、失败保留旧值、busy、任务查询。"""
from __future__ import annotations

import asyncio
import time

import httpx
import respx

from ofa.ids import iso_from_epoch
from ofa.tencent import credits as credits_module
from ofa.tencent.credits import extract_resource_accounts

BILLING_CN = 'https://www.codebuddy.cn/v2/billing/meter/get-user-resource'
TERMINAL = {'done', 'error', 'cancelled'}


def billing_ok(remain: int = 1234, size: int = 2000, end: str = '2026-12-03 00:00:00') -> httpx.Response:
    return httpx.Response(
        200,
        json={
            'code': 0,
            'data': {
                'Response': {
                    'Accounts': [
                        {
                            'CycleCapacitySize': size,
                            'CycleCapacityRemain': remain,
                            'CycleCapacityUsed': size - remain,
                            'CycleEndTime': end,
                        }
                    ]
                }
            },
        },
    )


async def wait_job(client, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = (await client.get(f'/api/jobs/{job_id}')).json()
        if last.get('status') in TERMINAL:
            return last
        await asyncio.sleep(0.01)
    raise AssertionError(f'任务未在 {timeout}s 内结束：{last}')


async def test_credits_refresh_returns_202_and_updates_account(client, seed_account) -> None:
    account = seed_account()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BILLING_CN).mock(return_value=billing_ok())
        accepted = await client.post(f"/api/accounts/{account['id']}/credits/refresh")
        assert accepted.status_code == 202
        job_id = accepted.json()['jobId']
        job = await wait_job(client, job_id)
    assert job['status'] == 'done'
    assert job['type'] == 'credits.refresh'
    assert job['total'] == 1
    assert job['result']['ok'] == 1
    assert job['result']['accounts'][0]['remaining'] == 1234

    detail = (await client.get(f"/api/accounts/{account['id']}")).json()
    assert detail['credits']['remaining'] == 1234
    assert detail['credits']['capacity'] == 2000
    assert detail['credits']['soonestExpireAt'] == '2026-12-03T00:00:00+08:00'
    assert detail['credits']['stale'] is False
    assert detail['credits']['error'] is None


async def test_credits_refresh_dedupes_in_flight_job(client, runtime, seed_account, monkeypatch) -> None:
    account = seed_account()
    gate = asyncio.Event()

    async def slow_refresh(account_id: str, *, force: bool = False) -> dict:
        await gate.wait()
        return {
            'accountId': account_id,
            'ok': True,
            'remaining': 1,
            'capacity': 2,
            'soonestExpireAt': None,
            'cached': False,
            'error': None,
        }

    monkeypatch.setattr(runtime.credits, 'refresh', slow_refresh)
    first = await client.post(f"/api/accounts/{account['id']}/credits/refresh")
    second = await client.post(f"/api/accounts/{account['id']}/credits/refresh")
    assert first.status_code == 202
    assert second.status_code == 200
    assert first.json()['jobId'] == second.json()['jobId']
    gate.set()
    await wait_job(client, first.json()['jobId'])


async def test_credits_cache_prevents_second_upstream_call(client, seed_account) -> None:
    account = seed_account()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(BILLING_CN).mock(return_value=billing_ok())
        first_job = (
            await client.post(f"/api/accounts/{account['id']}/credits/refresh")
        ).json()['jobId']
        await wait_job(client, first_job)
        second_job = (
            await client.post(f"/api/accounts/{account['id']}/credits/refresh")
        ).json()['jobId']
        job = await wait_job(client, second_job)
    assert route.call_count == 1
    assert job['result']['accounts'][0]['cached'] is True
    assert job['result']['accounts'][0]['cacheAgeSec'] is not None


async def test_credits_error_keeps_previous_values(client, runtime, seed_account) -> None:
    account = seed_account()
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(BILLING_CN).mock(return_value=billing_ok(remain=777))
        job_id = (await client.post(f"/api/accounts/{account['id']}/credits/refresh")).json()['jobId']
        await wait_job(client, job_id)
        runtime.credits.invalidate(account['id'])
        route.mock(return_value=httpx.Response(500, json={'code': 500, 'msg': 'boom'}))
        failed_job = (await client.post(f"/api/accounts/{account['id']}/credits/refresh")).json()['jobId']
        job = await wait_job(client, failed_job)

    result = job['result']['accounts'][0]
    assert job['status'] == 'done'
    assert result['ok'] is False
    assert result['error']['code'] == 'upstream_error'
    assert job['result']['failed'] == 1

    detail = (await client.get(f"/api/accounts/{account['id']}")).json()
    assert detail['credits']['remaining'] == 777
    assert '查询积分失败' in detail['credits']['error']


async def test_credits_timeout_is_reported(client, runtime, seed_account) -> None:
    account = seed_account()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BILLING_CN).mock(side_effect=httpx.ReadTimeout('slow'))
        job_id = (await client.post(f"/api/accounts/{account['id']}/credits/refresh")).json()['jobId']
        job = await wait_job(client, job_id)
    assert job['result']['accounts'][0]['error']['code'] == 'upstream_timeout'
    detail = (await client.get(f"/api/accounts/{account['id']}")).json()
    assert '超时' in detail['credits']['error']


async def test_refresh_all_accounts(client, seed_account) -> None:
    seed_account(uid='u-11111111', nickname='a')
    seed_account(uid='u-22222222', nickname='b')
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BILLING_CN).mock(return_value=billing_ok())
        accepted = await client.post('/api/accounts/credits/refresh')
        assert accepted.status_code == 202
        job = await wait_job(client, accepted.json()['jobId'])
    assert job['total'] == 2
    assert job['progress'] == 2
    assert job['result']['ok'] == 2
    assert len(job['result']['accounts']) == 2


async def test_refresh_all_dedupes(client, runtime, seed_account, monkeypatch) -> None:
    seed_account()
    gate = asyncio.Event()

    async def slow_refresh(account_id: str, *, force: bool = False) -> dict:
        await gate.wait()
        return {'accountId': account_id, 'ok': True, 'remaining': 0, 'capacity': 1, 'error': None}

    monkeypatch.setattr(runtime.credits, 'refresh', slow_refresh)
    first = await client.post('/api/accounts/credits/refresh')
    second = await client.post('/api/accounts/credits/refresh')
    assert first.status_code == 202
    assert second.status_code == 200
    assert first.json()['jobId'] == second.json()['jobId']
    gate.set()
    await wait_job(client, first.json()['jobId'])


async def test_delete_busy_account_returns_409(client, runtime, seed_account, monkeypatch) -> None:
    account = seed_account()
    gate = asyncio.Event()

    async def slow_refresh(account_id: str, *, force: bool = False) -> dict:
        await gate.wait()
        return {'accountId': account_id, 'ok': True, 'remaining': 0, 'capacity': 1, 'error': None}

    monkeypatch.setattr(runtime.credits, 'refresh', slow_refresh)
    job_id = (await client.post(f"/api/accounts/{account['id']}/credits/refresh")).json()['jobId']
    busy = await client.delete(f"/api/accounts/{account['id']}")
    assert busy.status_code == 409
    assert busy.json()['error']['code'] == 'account_busy'
    gate.set()
    await wait_job(client, job_id)
    assert (await client.delete(f"/api/accounts/{account['id']}")).status_code == 200


async def test_job_not_found(client) -> None:
    response = await client.get('/api/jobs/job_missing')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'job_not_found'


async def test_jobs_list_filter_and_limit(client, runtime) -> None:
    def insert(job_id: str, status: str) -> None:
        with runtime.db.write() as conn:
            conn.execute(
                'INSERT INTO jobs (id, type, status, progress, total, message, created_at, updated_at)'
                ' VALUES (?, ?, ?, 0, 1, ?, ?, ?)',
                (job_id, 'credits.refresh', status, '', '2026-11-25T22:00:00+08:00', '2026-11-25T22:00:00+08:00'),
            )

    insert('job_1', 'running')
    insert('job_2', 'running')
    insert('job_3', 'done')

    running = (await client.get('/api/jobs?status=running&limit=1')).json()['jobs']
    assert len(running) == 1
    assert running[0]['status'] == 'running'
    all_jobs = (await client.get('/api/jobs')).json()['jobs']
    assert len(all_jobs) == 3
    assert set(all_jobs[0]) == {
        'id',
        'type',
        'status',
        'progress',
        'total',
        'message',
        'result',
        'error',
        'createdAt',
        'updatedAt',
    }


async def test_jobs_list_invalid_status(client) -> None:
    response = await client.get('/api/jobs?status=weird')
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'


def test_recover_stale_jobs(runtime) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO jobs (id, type, status, progress, total, message, created_at, updated_at)'
            " VALUES ('job_stale', 'credits.refresh', 'running', 0, 2, '', '2026-11-25T22:00:00+08:00',"
            " '2026-11-25T22:00:00+08:00')"
        )
    assert runtime.jobs.recover_stale() == 1
    job = runtime.jobs.get('job_stale')
    assert job['status'] == 'error'
    assert job['error']['code'] == 'job_interrupted'


async def test_job_service_dedupe_and_result(runtime) -> None:
    gate = asyncio.Event()

    async def runner(handle) -> dict:
        handle.set_progress(0, 'start')
        await gate.wait()
        handle.set_progress(1, 'done')
        return {'value': 42}

    job_id, created = runtime.jobs.submit('credits.refresh', runner, dedupe_key='unit:key', total=1)
    assert created is True
    same_id, created_again = runtime.jobs.submit('credits.refresh', runner, dedupe_key='unit:key', total=1)
    assert same_id == job_id
    assert created_again is False
    gate.set()
    for _ in range(200):
        job = runtime.jobs.get(job_id)
        if job['status'] == 'done':
            break
        await asyncio.sleep(0.01)
    assert job['status'] == 'done'
    assert job['result'] == {'value': 42}
    assert job['progress'] == 1


async def test_job_service_reports_runner_failure(runtime) -> None:
    class Boom(RuntimeError):
        code = 'upstream_error'
        message = '炸了'

    async def runner(handle) -> dict:
        raise Boom('boom')

    job_id, _ = runtime.jobs.submit('credits.refresh', runner)
    for _ in range(200):
        job = runtime.jobs.get(job_id)
        if job['status'] in TERMINAL:
            break
        await asyncio.sleep(0.01)
    assert job['status'] == 'error'
    assert job['error'] == {'code': 'upstream_error', 'message': '炸了'}


def test_credit_parsing_helpers() -> None:
    assert credits_module.round_credits(1000.0) == 1000
    assert credits_module.round_credits(12.5) == 12.5
    item = {
        'CycleCapacitySize': 2000,
        'CycleCapacityRemain': 2500,  # 脏数据：超过 size，要被钳位
        'CycleCapacityUsed': 0,
        'CycleEndTime': '2026-12-03 00:00:00',
    }
    assert credits_module.package_remain(item) == 2000
    assert credits_module.package_capacity(item) == 2000
    expiry = credits_module.package_expiry(item)
    assert expiry is not None
    assert iso_from_epoch(expiry).startswith('2026-12-03T00:00:00')
    fallback = {'CapacityRemain': 12, 'CapacitySize': 40}
    assert credits_module.package_remain(fallback) == 12
    assert credits_module.package_capacity(fallback) == 40
    assert credits_module.package_expiry({'CycleEndTime': 'bad'}) is None


def test_extract_resource_accounts_shapes() -> None:
    accounts = [{'a': 1}]
    assert extract_accounts_helper({'Accounts': accounts}) == accounts
    assert extract_accounts_helper({'Response': {'Accounts': accounts}}) == accounts
    assert extract_accounts_helper({'Data': {'Response': {'Accounts': accounts}}}) == accounts
    assert extract_accounts_helper({'nope': 1}) is None


def extract_accounts_helper(payload):
    from ofa.tencent.credits import extract_resource_accounts

    return extract_resource_accounts(payload)
