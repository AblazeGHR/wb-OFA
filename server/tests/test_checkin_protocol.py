"""签到 / 活跃上报 / 成长任务协议（全部 mock 上游，不联网）。"""
from __future__ import annotations

import json

import httpx
import respx

from ofa.tencent.checkin import CheckinClient, activity_event

CN_CHECKIN = 'https://www.codebuddy.cn/v2/billing/meter/daily-checkin'
CN_REPORT = 'https://www.codebuddy.cn/v2/report'
AI_CHECKIN = 'https://www.workbuddy.ai/billing/meter/daily-checkin'
AI_REPORT = 'https://www.workbuddy.ai/v2/report'
CN_STREAK = 'https://copilot.tencent.com/activity/growth/streak'
CN_REDEEM = 'https://copilot.tencent.com/activity/growth/redeem'

SECRETS = {
    'access_token': 'tok-test-abcdef123456',
    'refresh_token': 'rt-test-abcdef123456',
    'uid': 'u-12345678',
    'enterprise_id': 'ent-1',
    'domain': 'www.codebuddy.cn',
}


async def test_daily_checkin_success(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHECKIN).mock(return_value=httpx.Response(200, json={'code': 0, 'data': {}}))
        result = await client.daily_checkin('cn', SECRETS)
    assert result.status == 'ok'
    assert result.ok is True
    request = route.calls.last.request
    assert request.headers['Authorization'].startswith('Bearer tok-test-')
    assert request.headers['X-User-Id'] == 'u-12345678'
    assert json.loads(request.content or b'{}') == {}


async def test_daily_checkin_already_is_idempotent(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHECKIN).mock(
            return_value=httpx.Response(200, json={'code': 10001, 'msg': '今日已签到'})
        )
        result = await client.daily_checkin('cn', SECRETS)
    assert result.status == 'already'
    assert result.ok is True
    assert '已签到' in result.message


async def test_daily_checkin_already_by_message(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHECKIN).mock(
            return_value=httpx.Response(200, json={'code': 400, 'msg': 'already checked in'})
        )
        result = await client.daily_checkin('cn', SECRETS)
    assert result.status == 'already'


async def test_code_10001_with_failure_message_is_not_already(settings) -> None:
    """上游会用 10001 表示“本次失败”，不能只看业务码判成已签到。"""
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHECKIN).mock(
            return_value=httpx.Response(200, json={'code': 10001, 'msg': '签到失败，请稍后重试'})
        )
        result = await client.daily_checkin('cn', SECRETS)
    assert result.status == 'failed'
    assert result.ok is False


async def test_daily_checkin_ai_is_skipped_without_request(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(AI_CHECKIN).mock(return_value=httpx.Response(200, json={'code': 0}))
        result = await client.daily_checkin('ai', SECRETS)
    assert result.status == 'skipped'
    assert result.ok is True
    assert route.call_count == 0


async def test_daily_checkin_failure_is_structured(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHECKIN).mock(
            return_value=httpx.Response(200, json={'code': 10085, 'msg': 'risk control'})
        )
        result = await client.daily_checkin('cn', SECRETS)
    assert result.status == 'failed'
    assert result.ok is False
    assert result.code == 10085
    assert 'risk control' in result.message


async def test_daily_checkin_timeout_is_failed(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHECKIN).mock(side_effect=httpx.ReadTimeout('slow'))
        result = await client.daily_checkin('cn', SECRETS)
    assert result.status == 'failed'
    assert '超时' in result.message


async def test_activity_report_payload_shape(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_REPORT).mock(return_value=httpx.Response(200, json={'code': 0}))
        result = await client.report_activity('cn', SECRETS)
    assert result.status == 'ok'
    body = json.loads(route.calls.last.request.content)
    assert isinstance(body, list) and len(body) == 1
    event = body[0]
    assert event['eventCode'] == 'chat_request_send'
    assert event['userId'] == 'u-12345678'
    assert event['conversationId'] == event['rootRequestId']
    assert event['agentType'] == 'conversation'


async def test_activity_report_ai_uses_global_base(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(AI_REPORT).mock(return_value=httpx.Response(200, json={'code': 0}))
        result = await client.report_activity('ai', SECRETS)
    assert result.status == 'ok'
    assert route.called


async def test_activity_report_without_uid_is_failed(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_REPORT).mock(return_value=httpx.Response(200, json={'code': 0}))
        result = await client.report_activity('cn', {'access_token': 'tok'})
    assert result.status == 'failed'
    assert route.call_count == 0


def test_activity_event_contains_all_required_fields() -> None:
    event = activity_event('u-1', now_ms=1_700_000_000_000, conversation_id='ofa-x')
    assert event['userId'] == 'u-1'
    assert event['presentAt'] == 1_700_000_000_000
    assert event['requestId'] == 'ofa-x-r1'
    assert event['mentionContexts'] == [] and event['knowledgeId'] == []


async def test_growth_state_parses_days_and_tiers(settings) -> None:
    client = CheckinClient(settings)
    payload = {
        'code': 0,
        'data': {
            'streak': {'days': 15},
            'redemption_status': {
                'tier_7d_status': 'claimed',
                'tier_14d_status': 'available',
                'tier_28d_status': 'locked',
                'tiers': [
                    {'tier': '7d', 'days': 7, 'credit': 50},
                    {'tier': '14d', 'days': 14, 'credit': 100},
                    {'tier': '28d', 'days': 28, 'credit': 200},
                ],
            },
        },
    }
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_STREAK).mock(return_value=httpx.Response(200, json=payload))
        state = await client.growth_state('cn', SECRETS)
    assert state.ok is True
    assert state.days == 15
    eligible = state.eligible_tier()
    assert eligible is not None and eligible.tier == '14d'


async def test_growth_redeem_success_returns_granted_credit(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_REDEEM).mock(
            return_value=httpx.Response(200, json={'code': 0, 'data': {'credit_granted': 100}})
        )
        result = await client.growth_redeem('cn', SECRETS, '14d')
    assert result.status == 'ok'
    assert result.credit_granted == 100
    body = json.loads(route.calls.last.request.content)
    assert body['tier'] == '14d'
    assert body['client_token'].startswith('redeem-14d-')


async def test_growth_redeem_duplicate_is_normal_state(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_REDEEM).mock(
            return_value=httpx.Response(409, json={'code': 409, 'msg': 'duplicate redeem'})
        )
        result = await client.growth_redeem('cn', SECRETS, '7d')
    assert result.status == 'already'
    assert result.ok is True


async def test_growth_skipped_for_ai_variant(settings) -> None:
    client = CheckinClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post('https://www.workbuddy.ai/activity/growth/redeem').mock(
            return_value=httpx.Response(200, json={'code': 0})
        )
        state = await client.growth_state('ai', SECRETS)
        redeem = await client.growth_redeem('ai', SECRETS, '7d')
    assert state.ok is False
    assert redeem.status == 'skipped'
    assert route.call_count == 0
