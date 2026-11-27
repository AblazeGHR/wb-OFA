"""自动轮换执行器：sidecar mock、日志、跳过、失败、restartRequired。"""
from __future__ import annotations

import dataclasses
import json

import httpx
import respx

from ofa.accounts.rotate import RotateError
from ofa.ids import iso_after
from tests.test_api_switch import SIDECAR, sidecar_up

SWITCH_JOB = {
    'id': 'sjob_rotate',
    'type': 'switch.run',
    'status': 'done',
    'progress': 100,
    'total': 100,
    'message': 'CLI settings 已更新',
    'result': {
        'ok': True,
        'target': 'cli',
        'uidMasked': 'u***5678',
        'nickname': 'Ablaze',
        'restartRequired': False,
    },
    'error': None,
}


def clients_payload(*, running: bool = False) -> dict:
    return {
        'clients': [
            {
                'target': 'cli',
                'installed': True,
                'running': running,
                'runningKnown': True,
                'supported': True,
                'version': None,
                'accountId': None,
                'detail': {},
            }
        ],
        'probedAt': '2026-11-26T00:00:00+08:00',
    }


def fake_credits(monkeypatch, runtime, *, ok: bool = True):
    async def refresh(account_id, *, force=False, reason='billing'):
        return {'ok': ok, 'accountId': account_id, 'remaining': None, 'cached': False, 'error': None}

    monkeypatch.setattr(runtime.credits, 'refresh', refresh)


def seed_with_credits(runtime, seed_account, **kwargs):
    account = seed_account(**kwargs)
    return account


async def test_run_switches_cli_and_writes_log(runtime, seed_account, monkeypatch) -> None:
    soon = seed_account(uid='u-11111111', access_token='tok-rotate-abcdef123456')
    later = seed_account(uid='u-22222222')
    runtime.store.save_credits(soon['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400 * 2))
    runtime.store.save_credits(later['id'], remaining=900, capacity=1000, soonest_expire_at=iso_after(86400 * 20))
    fake_credits(monkeypatch, runtime)

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        switch_route = mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=SWITCH_JOB))
        result = await runtime.rotate.run(source='test')

    assert result['status'] == 'done'
    assert result['account']['id'] == soon['id']
    assert result['restartRequired'] is False
    assert result['sidecarJobId'] == 'sjob_rotate'
    assert 'tok-rotate-abcdef123456' not in json.dumps(result)

    sent = json.loads(switch_route.calls.last.request.content)
    assert sent['target'] == 'cli'
    assert sent['account']['id'] == soon['id']
    assert sent['account']['accessToken'] == 'tok-rotate-abcdef123456'
    assert sent['options']['restart'] is True

    logs = runtime.store.list_checkin_logs(soon['id'])
    assert (logs[0]['kind'], logs[0]['status']) == ('rotate', 'ok')


async def test_richest_strategy_picks_largest(runtime, seed_account, monkeypatch) -> None:
    small = seed_account(uid='u-11111111')
    big = seed_account(uid='u-22222222')
    runtime.store.save_credits(small['id'], remaining=10, capacity=1000, soonest_expire_at=iso_after(86400))
    runtime.store.save_credits(big['id'], remaining=800, capacity=1000, soonest_expire_at=iso_after(86400 * 30))
    runtime.settings_store.update({'autoRotate': {'strategy': 'richest'}})
    fake_credits(monkeypatch, runtime)

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        route = mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=SWITCH_JOB))
        result = await runtime.rotate.run()

    assert result['account']['id'] == big['id']
    assert json.loads(route.calls.last.request.content)['account']['id'] == big['id']


async def test_skips_when_cli_session_is_active(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(account['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400))
    fake_credits(monkeypatch, runtime)

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(
            return_value=httpx.Response(200, json=clients_payload(running=True))
        )
        switch_route = mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'x'})
        )
        result = await runtime.rotate.run()

    assert result['status'] == 'skipped'
    assert result['reason'] == 'cli_session_active'
    assert switch_route.call_count == 0
    logs = runtime.store.list_checkin_logs(account['id'])
    assert (logs[0]['kind'], logs[0]['status']) == ('rotate', 'skipped')


async def test_switches_while_running_when_setting_enabled(runtime, seed_account, monkeypatch) -> None:
    """开启 switchWhenRunning 后，CLI 运行中也写新账号，但请求不重启。"""
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(account['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400))
    runtime.settings_store.update({'autoRotate': {'switchWhenRunning': True}})
    fake_credits(monkeypatch, runtime)

    live_job = json.loads(json.dumps(SWITCH_JOB))
    live_job['result']['restartRequired'] = True

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(
            return_value=httpx.Response(200, json=clients_payload(running=True))
        )
        route = mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'})
        )
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=live_job))
        result = await runtime.rotate.run()

    body = json.loads(route.calls.last.request.content)
    assert body['options']['restart'] is False
    assert result['status'] == 'done'
    assert result['liveSessionActive'] is True
    assert '未重启' in result['message']
    logs = runtime.store.list_checkin_logs(account['id'])
    assert (logs[0]['kind'], logs[0]['status']) == ('rotate', 'ok')


async def test_sidecar_failure_raises_with_log(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(account['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400))
    fake_credits(monkeypatch, runtime)

    error = {'error': {'code': 'switch_in_progress', 'message': '已有切换任务', 'details': {'jobId': 'j'}}}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(409, json=error))
        try:
            await runtime.rotate.run()
        except RotateError as exc:
            assert exc.code == 'switch_in_progress'
            assert exc.details == {'jobId': 'j'}
        else:  # pragma: no cover
            raise AssertionError('应当抛 RotateError')

    logs = runtime.store.list_checkin_logs(account['id'])
    assert logs[0]['status'] == 'failed'


async def test_restart_required_is_marked_but_done(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(account['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400))
    fake_credits(monkeypatch, runtime)
    job = {**SWITCH_JOB, 'result': {**SWITCH_JOB['result'], 'restartRequired': True}}

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'}))
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=job))
        result = await runtime.rotate.run()

    assert result['status'] == 'done'
    assert result['restartRequired'] is True
    logs = runtime.store.list_checkin_logs(account['id'])
    assert '重启' in logs[0]['message']


async def test_no_candidate_skips_without_switch_or_log(runtime, seed_account, monkeypatch) -> None:
    first = seed_account(uid='u-11111111')
    second = seed_account(uid='u-22222222')
    runtime.store.save_credits(first['id'], remaining=0, capacity=1000, soonest_expire_at=iso_after(86400))
    runtime.store.set_status(second['id'], 'need_relogin')
    fake_credits(monkeypatch, runtime)

    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        switch_route = mock.post(f'{SIDECAR}/switch').mock(
            return_value=httpx.Response(202, json={'jobId': 'x'})
        )
        result = await runtime.rotate.run()

    assert result['status'] == 'skipped'
    assert result['reason'] == 'no_candidate'
    assert switch_route.call_count == 0
    assert runtime.db.scalar("SELECT COUNT(*) FROM checkin_logs WHERE kind = 'rotate'") == 0


async def test_credits_failure_does_not_abort_rotation(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(account['id'], remaining=42, capacity=1000, soonest_expire_at=iso_after(86400))

    async def broken(account_id, *, force=False, reason='billing'):
        raise RuntimeError('credits down')

    monkeypatch.setattr(runtime.credits, 'refresh', broken)
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'}))
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=SWITCH_JOB))
        result = await runtime.rotate.run()

    assert result['status'] == 'done'
    assert result['credits']['failed'] == 1
    assert result['account']['id'] == account['id']


async def test_timeout_raises_switch_timeout(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(uid='u-11111111')
    runtime.store.save_credits(account['id'], remaining=100, capacity=1000, soonest_expire_at=iso_after(86400))
    fast = dataclasses.replace(runtime.settings, switch_timeout_sec=0.05, switch_poll_sec=0.01)
    runtime.settings = fast
    runtime.rotate.settings = fast  # 服务持有独立引用
    fake_credits(monkeypatch, runtime)
    running = {
        'id': 'sjob_rotate',
        'status': 'running',
        'progress': 10,
        'total': 100,
        'message': '慢慢写',
    }
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=clients_payload()))
        mock.post(f'{SIDECAR}/switch').mock(return_value=httpx.Response(202, json={'jobId': 'sjob_rotate'}))
        mock.get(f'{SIDECAR}/jobs/sjob_rotate').mock(return_value=httpx.Response(200, json=running))
        try:
            await runtime.rotate.run()
        except RotateError as exc:
            assert exc.code == 'switch_timeout'
        else:  # pragma: no cover
            raise AssertionError('应当超时')
    assert runtime.store.list_checkin_logs(account['id'])[0]['status'] == 'failed'


async def test_rotate_waits_for_checkin_serial_lock(runtime, seed_account, monkeypatch) -> None:
    import asyncio

    seed_account(uid='u-11111111')
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow_checkin(*, tasks=None, handle=None, source='api'):
        await gate.wait()
        return {'accounts': [], 'ok': 0, 'failed': 0, 'total': 0, 'tasks': ['checkin']}

    async def rotate_run(*, handle=None, source='manual'):
        entered.set()
        return {'status': 'done', 'reason': 'switched'}

    monkeypatch.setattr(runtime.checkin, 'run_all', slow_checkin)
    monkeypatch.setattr(runtime.rotate, 'run', rotate_run)

    checkin_job, created = runtime.tasks.submit_checkin(None)
    assert created is True
    await asyncio.sleep(0.02)  # 让签到先拿到串行锁
    rotate_job, rotate_created = runtime.tasks.submit_rotate('test')
    assert rotate_created is True
    await asyncio.sleep(0.05)
    assert entered.is_set() is False  # 轮换在排队

    gate.set()
    assert await runtime.jobs.wait(checkin_job, timeout=2)
    assert await runtime.jobs.wait(rotate_job, timeout=2)
    assert entered.is_set() is True
