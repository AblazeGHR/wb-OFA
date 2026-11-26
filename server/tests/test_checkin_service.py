"""签到编排：日志、积分流水、跳过语义、失败不改状态、同账号串行。"""
from __future__ import annotations

import asyncio

import httpx
import respx

from ofa.ids import iso_after
from ofa.tencent.checkin import ActivityResult, CheckinResult, CheckinStatus, GrowthState

BILLING_CN = 'https://www.codebuddy.cn/v2/billing/meter/get-user-resource'
FAR_FUTURE = iso_after(30 * 86400)


def billing_with(remain: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            'code': 0,
            'data': {
                'Response': {
                    'Accounts': [
                        {
                            'CycleCapacitySize': 1000,
                            'CycleCapacityRemain': remain,
                            'CycleCapacityUsed': 1000 - remain,
                            'CycleEndTime': '2026-12-03 00:00:00',
                        }
                    ]
                }
            },
        },
    )


def stub_actions(
    monkeypatch, runtime, *, checkin=None, status=None, report=None, growth=None, redeem=None
):
    if status is not None:
        monkeypatch.setattr(runtime.checkin.client, 'checkin_status', status)
    elif checkin is not None:
        # 默认「状态查询失败」→ 仍走 POST，保持既有用例语义
        async def failing_status(variant, secrets):
            return CheckinStatus(False, message='状态查询失败')

        monkeypatch.setattr(runtime.checkin.client, 'checkin_status', failing_status)
    if checkin is not None:
        monkeypatch.setattr(runtime.checkin.client, 'daily_checkin', checkin)
    if report is not None:
        monkeypatch.setattr(runtime.checkin.client, 'report_activity', report)
    if growth is not None:
        monkeypatch.setattr(runtime.checkin.client, 'growth_state', growth)
    if redeem is not None:
        monkeypatch.setattr(runtime.checkin.client, 'growth_redeem', redeem)


async def test_run_account_writes_logs_and_credit_event(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)
    runtime.store.save_credits(account['id'], remaining=100, capacity=1000, soonest_expire_at=None)

    async def fake_checkin(variant, secrets):
        return CheckinResult('ok', '签到成功')

    async def fake_report(variant, secrets):
        return ActivityResult('ok', '活跃上报成功')

    async def fake_growth(variant, secrets):
        return GrowthState(True, days=3, tiers=(), claimed={}, message='连登 3 天')

    stub_actions(monkeypatch, runtime, checkin=fake_checkin, report=fake_report, growth=fake_growth)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(BILLING_CN).mock(return_value=billing_with(150))
        result = await runtime.checkin.run_account(account['id'])

    assert result['ok'] is True
    assert result['checkin']['status'] == 'ok'
    assert result['active']['status'] == 'ok'
    assert result['credits']['delta'] == 50
    kinds = [(item['kind'], item['status']) for item in runtime.store.list_checkin_logs(account['id'], 10)]
    assert ('checkin', 'ok') in kinds
    assert ('active', 'ok') in kinds
    event = runtime.db.query_one('SELECT delta, reason FROM credit_events ORDER BY id DESC LIMIT 1')
    assert (event['delta'], event['reason']) == (50, 'checkin')


async def test_ai_account_checkin_is_skipped(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(variant='ai', token_expires_at=FAR_FUTURE)

    async def fake_report(variant, secrets):
        return ActivityResult('ok', '活跃上报成功')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'cached': False, 'error': None}

    stub_actions(monkeypatch, runtime, report=fake_report)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)
    result = await runtime.checkin.run_account(account['id'])

    assert result['ok'] is True
    assert result['checkin']['status'] == 'skipped'
    assert result['active']['growth']['status'] == 'skipped'
    logs = runtime.store.list_checkin_logs(account['id'], 10)
    assert any(item['kind'] == 'checkin' and item['status'] == 'skipped' for item in logs)


async def test_checkin_failure_keeps_account_status(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)

    async def failing(variant, secrets):
        return CheckinResult('failed', '签到失败（code=10085）', 10085)

    async def fake_report(variant, secrets):
        return ActivityResult('failed', '活跃上报失败（code=500）')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': False, 'remaining': None, 'error': {'code': 'upstream_error', 'message': 'x'}}

    stub_actions(monkeypatch, runtime, checkin=failing, report=fake_report)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)
    result = await runtime.checkin.run_account(account['id'])

    assert result['ok'] is False
    assert runtime.store.get_row(account['id'])['status'] == 'active'
    logs = runtime.store.list_checkin_logs(account['id'], 10)
    assert any(item['kind'] == 'checkin' and item['status'] == 'failed' for item in logs)


async def test_refresh_failure_marks_need_relogin_but_still_runs(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(refresh_token='rt-old-abcdef123456', token_expires_at=iso_after(3600))

    async def fake_checkin(variant, secrets):
        return CheckinResult('ok', '签到成功')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'error': None}

    stub_actions(monkeypatch, runtime, checkin=fake_checkin)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)
    with respx.mock(assert_all_called=False) as mock:
        mock.post('https://copilot.tencent.com/v2/plugin/auth/token/refresh').mock(
            return_value=httpx.Response(401, json={'code': 12153})
        )
        result = await runtime.checkin.run_account(account['id'], tasks=('checkin',))

    assert result['refresh']['reason'] == 'refresh_failed'
    assert result['ok'] is False
    assert result['checkin']['status'] == 'ok'  # 续期失败不阻止当次签到尝试
    assert runtime.store.get_row(account['id'])['status'] == 'need_relogin'


async def test_growth_redeem_runs_when_tier_eligible(runtime, seed_account, monkeypatch) -> None:
    from ofa.tencent.checkin import GrowthRedeemResult, GrowthTier

    account = seed_account(token_expires_at=FAR_FUTURE)

    async def fake_report(variant, secrets):
        return ActivityResult('ok', 'ok')

    async def fake_growth(variant, secrets):
        return GrowthState(
            True,
            days=16,
            tiers=(GrowthTier('7d', 7, 50), GrowthTier('14d', 14, 100)),
            claimed={'7d': True, '14d': False, '28d': False},
        )

    async def fake_redeem(variant, secrets, tier):
        return GrowthRedeemResult('ok', tier=tier, credit_granted=100, message='连登奖励已领取')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'error': None}

    stub_actions(monkeypatch, runtime, report=fake_report, growth=fake_growth, redeem=fake_redeem)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)
    result = await runtime.checkin.run_account(account['id'], tasks=('active',))

    assert result['active']['growth']['status'] == 'ok'
    assert result['active']['growth']['tier'] == '14d'
    assert result['active']['growth']['creditGranted'] == 100


async def test_run_all_reports_progress(runtime, seed_account, monkeypatch) -> None:
    seed_account(uid='u-11111111', token_expires_at=FAR_FUTURE)
    seed_account(uid='u-22222222', token_expires_at=FAR_FUTURE)

    async def fake_checkin(variant, secrets):
        return CheckinResult('ok', 'ok')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'error': None}

    stub_actions(monkeypatch, runtime, checkin=fake_checkin)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)

    class Handle:
        def __init__(self):
            self.total = 0
            self.progress = 0
            self.entered: list[str] = []

        def set_total(self, total):
            self.total = total

        def set_progress(self, value, message=None):
            self.progress = value

        def enter_account(self, account_id):
            self.entered.append(account_id)

        def exit_account(self, account_id):
            pass

    handle = Handle()
    result = await runtime.checkin.run_all(tasks=('checkin',), handle=handle)
    assert handle.total == 2
    assert handle.progress == 2
    assert len(handle.entered) == 2
    assert result['total'] == 2
    assert result['ok'] == 2
    assert result['failed'] == 0


async def test_same_account_runs_are_serialized(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)
    state = {'active': 0, 'max': 0}

    async def slow_checkin(variant, secrets):
        state['active'] += 1
        state['max'] = max(state['max'], state['active'])
        await asyncio.sleep(0.05)
        state['active'] -= 1
        return CheckinResult('ok', 'ok')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'error': None}

    stub_actions(monkeypatch, runtime, checkin=slow_checkin)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)
    await asyncio.gather(
        runtime.checkin.run_account(account['id'], tasks=('checkin',)),
        runtime.checkin.run_account(account['id'], tasks=('checkin',)),
    )
    assert state['max'] == 1


async def test_report_ok_but_growth_readback_fails_is_reported(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)

    async def fake_report(variant, secrets):
        return ActivityResult('ok', '活跃上报成功')

    async def failing_growth(variant, secrets):
        return GrowthState(False, message='HTTP 401')

    async def no_credits(account_id, *, force=False, reason='billing'):
        return {'ok': True, 'remaining': None, 'error': None}

    stub_actions(monkeypatch, runtime, report=fake_report, growth=failing_growth)
    monkeypatch.setattr(runtime.credits, 'refresh', no_credits)
    result = await runtime.checkin.run_account(account['id'], tasks=('active',))
    active = result['active']
    assert active['status'] == 'ok'
    assert active['growth']['status'] == 'skipped'
    assert '连登回读失败' in active['message']


async def test_checkin_short_circuits_when_already_checked_in(
    runtime, seed_account, monkeypatch
) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)

    async def already(variant, secrets):
        return CheckinStatus(True, today_checked_in=True, message='今日已签到')

    async def must_not_post(variant, secrets):
        raise AssertionError('已签到时不应再 POST daily-checkin')

    stub_actions(monkeypatch, runtime, checkin=must_not_post, status=already)
    result = await runtime.checkin.run_account(account['id'], tasks=('checkin',))

    assert result['checkin']['status'] == 'already'
    assert result['checkin']['checkedInToday'] is True
    assert result['ok'] is True
    logs = [(item['kind'], item['status']) for item in runtime.store.list_checkin_logs(account['id'], 10)]
    assert ('checkin', 'already') in logs
    stored = runtime.store.get_public(account['id'])
    assert stored['checkedInToday'] is True


async def test_checkin_status_failure_falls_back_to_post(runtime, seed_account, monkeypatch) -> None:
    account = seed_account(token_expires_at=FAR_FUTURE)
    calls: list[str] = []

    async def broken_status(variant, secrets):
        return CheckinStatus(False, message='状态接口 401')

    async def ok_checkin(variant, secrets):
        calls.append('post')
        return CheckinResult('ok', '签到成功')

    stub_actions(monkeypatch, runtime, checkin=ok_checkin, status=broken_status)
    result = await runtime.checkin.run_account(account['id'], tasks=('checkin',))

    assert calls == ['post']
    assert result['checkin']['status'] == 'ok'
    assert result['ok'] is True
