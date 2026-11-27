"""今日签到状态：上游查询、本地回写、API 形状（全部 mock 上游）。"""
from __future__ import annotations

import httpx
import respx

from ofa.tencent.checkin import CheckinClient, CheckinResult, CheckinStatus

ACTIVITY = 'https://www.codebuddy.cn/v2/billing/meter/checkin-activity-status'
STATUS = 'https://www.codebuddy.cn/v2/billing/meter/checkin-status'

SECRETS = {
    'access_token': 'tok-test-abcdef123456',
    'refresh_token': 'rt-test-abcdef123456',
    'uid': 'u-12345678',
    'enterprise_id': 'ent-1',
    'domain': 'www.codebuddy.cn',
}


async def test_status_reads_activity_endpoint(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(ACTIVITY).mock(
            return_value=httpx.Response(
                200,
                json={'code': 0, 'data': {'today_checked_in': True, 'streak': {'days': 3}}},
            )
        )
        result = await client.checkin_status('cn', SECRETS)
    assert result.ok is True
    assert result.today_checked_in is True
    assert result.streak_days == 3
    assert route.call_count == 1


async def test_status_falls_back_to_legacy_path_on_404(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        first = mock.post(ACTIVITY).mock(return_value=httpx.Response(404))
        second = mock.post(STATUS).mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'todayCheckedIn': 1}})
        )
        result = await client.checkin_status('cn', SECRETS)
    assert result.ok is True
    assert result.today_checked_in is True
    assert first.call_count == 1
    assert second.call_count == 1


async def test_status_ai_is_unsupported_without_request(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(ACTIVITY).mock(return_value=httpx.Response(200, json={'code': 0}))
        result = await client.checkin_status('ai', SECRETS)
    assert result.ok is True
    assert result.supported is False
    assert result.today_checked_in is False
    assert route.call_count == 0


async def test_status_failure_is_structured(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(ACTIVITY).mock(
            return_value=httpx.Response(200, json={'code': 10085, 'msg': 'risk control'})
        )
        result = await client.checkin_status('cn', SECRETS)
    assert result.ok is False
    assert result.today_checked_in is False
    assert 'risk control' in result.message


async def test_checkin_ok_marks_last_checkin(runtime, seed_account, monkeypatch) -> None:
    account = seed_account()

    async def fake_checkin(variant, secrets):
        return CheckinResult('ok', '签到成功')

    async def fake_credits(account_id, **kwargs):
        return {'ok': True, 'remaining': None}

    async def no_status(variant, secrets):
        return CheckinStatus(False, message='状态查询失败')

    monkeypatch.setattr(runtime.checkin.client, 'checkin_status', no_status)
    monkeypatch.setattr(runtime.checkin.client, 'daily_checkin', fake_checkin)
    monkeypatch.setattr(runtime.credits, 'refresh', fake_credits)
    result = await runtime.checkin.run_account(account['id'], tasks=('checkin',))

    assert result['checkin']['checkedInToday'] is True
    public = runtime.store.get_public(account['id'])
    assert public is not None
    assert public['checkedInToday'] is True
    assert public['lastCheckinAt']


async def test_already_marks_last_checkin(runtime, seed_account, monkeypatch) -> None:
    account = seed_account()

    async def fake_checkin(variant, secrets):
        return CheckinResult('already', '今日已签到', 10001)

    async def fake_credits(account_id, **kwargs):
        return {'ok': True, 'remaining': None}

    async def no_status(variant, secrets):
        return CheckinStatus(False, message='状态查询失败')

    monkeypatch.setattr(runtime.checkin.client, 'checkin_status', no_status)
    monkeypatch.setattr(runtime.checkin.client, 'daily_checkin', fake_checkin)
    monkeypatch.setattr(runtime.credits, 'refresh', fake_credits)
    result = await runtime.checkin.run_account(account['id'], tasks=('checkin',))

    assert result['checkin']['status'] == 'already'
    assert runtime.store.get_public(account['id'])['checkedInToday'] is True


async def test_status_api_local_and_probe(runtime, client, seed_account, monkeypatch) -> None:
    account = seed_account()
    calls: list[str] = []

    async def fake_status(variant, secrets):
        calls.append(variant)
        return CheckinStatus(True, today_checked_in=True, streak_days=5)

    monkeypatch.setattr(runtime.checkin.client, 'checkin_status', fake_status)

    local = (await client.get('/api/checkin/status')).json()
    assert local['probedAt'] is None
    entry = next(item for item in local['accounts'] if item['accountId'] == account['id'])
    assert entry['checkedInToday'] is False
    assert entry['source'] == 'local'
    assert calls == []

    probed = (await client.get('/api/checkin/status?probe=true')).json()
    assert probed['probedAt']
    entry = next(item for item in probed['accounts'] if item['accountId'] == account['id'])
    assert entry['checkedInToday'] is True
    assert entry['source'] == 'upstream'
    assert calls == ['cn']

    # 探测结果回写：后续列表不再依赖上游也能显示已签到
    listed = (await client.get('/api/accounts')).json()['accounts'][0]
    assert listed['checkedInToday'] is True
    assert listed['lastCheckinAt']


async def test_status_api_clears_wrong_local_checked_in(runtime, client, seed_account, monkeypatch) -> None:
    """上游明确今天没签时，清掉本地误记的 last_checkin_at。"""
    account = seed_account()
    runtime.store.mark_checked_in(account['id'])

    async def fake_status(variant, secrets):
        return CheckinStatus(True, today_checked_in=False)

    monkeypatch.setattr(runtime.checkin.client, 'checkin_status', fake_status)
    await client.get('/api/checkin/status?probe=true')

    public = runtime.store.get_public(account['id'])
    assert public['checkedInToday'] is False
    assert public['lastCheckinAt'] is None


async def test_status_api_ai_entry_is_unsupported(client, seed_account) -> None:
    seed_account(variant='ai', uid='u-ai-12345678')
    body = (await client.get('/api/checkin/status')).json()
    entry = body['accounts'][0]
    assert entry['supported'] is False
    assert entry['checkedInToday'] is False
    assert '国际版' in entry['message']
