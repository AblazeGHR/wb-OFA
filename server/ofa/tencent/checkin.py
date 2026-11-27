"""签到 / 活跃上报 / 成长任务协议。

端点（对齐参考实现 workbuddy-manager `upstream/internal/upstream/{client,report,growth_reward}.go`
与 wb-switch-core `checkin.rs`）：

| 动作 | 方法与路径 | 域 |
|---|---|---|
| 每日签到 | `POST {billing}/v2/billing/meter/daily-checkin`（国际版先试无 `/v2`） | billing |
| 活跃上报 | `POST {billing}/v2/report`（body 为 `[chat_request_send 事件]`） | billing |
| 连登状态 | `GET {chat}/activity/growth/streak` | growth |
| 里程碑兑换 | `POST {chat}/activity/growth/redeem` | growth |

语义约定：
- 签到**幂等**：`code=10001` / 文案含「已签到」「repeat」= `already`，不是错误。
- 国际版**没有签到**：发请求前直接 `skipped`，绝不空打上游。
- 成长任务（连登奖励）只有国内版有可靠数据（国际版 streak 实测 500），国际版 `skipped`。
- 任何失败都返回结构化结果，不伪造成功；消息统一 `scrub`，不含 token/uid。
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..security.redact import scrub
from . import realm
from .auth import AuthClient, UpstreamError, envelope

log = logging.getLogger(__name__)

REPORT_PATH = '/v2/report'
GROWTH_STREAK_PATH = '/activity/growth/streak'
GROWTH_REDEEM_PATH = '/activity/growth/redeem'

# 上游签到「今日已签到」业务码（参考实现：10001）
ALREADY_CHECKIN_CODE = 10001

_ALREADY_KEYWORDS = ('已签到', 'already', 'repeat', 'duplicate')
_NOT_ENOUGH_KEYWORDS = ('天数不足', '未达标', 'not enough', 'not eligible')
_INACTIVE_KEYWORDS = ('未开启', '未开放', '已过期', 'inactive', 'not enabled', 'not available')
# 上游有时用 code=10001 表示「本次请求失败」（文案含“失败/稍后重试”），
# 不能只凭业务码判成「已签到」，否则会把失败静默记为成功。
_FAILURE_KEYWORDS = ('失败', '稍后重试', 'error', 'fail', 'retry')


@dataclass(frozen=True, slots=True)
class CheckinResult:
    status: str  # ok | already | skipped | failed
    message: str = ''
    code: int | None = None

    @property
    def ok(self) -> bool:
        return self.status in ('ok', 'already', 'skipped')

    def public(self) -> dict[str, Any]:
        return {'status': self.status, 'message': self.message}


@dataclass(frozen=True, slots=True)
class CheckinStatus:
    """今日签到状态（只读查询，不触发签到）。

    `supported=False` 表示该档位没有签到体系（国际版），此时 `today_checked_in`
    恒为 False 且不应展示为“未签到”，前端按“不支持”处理。
    """

    ok: bool
    today_checked_in: bool = False
    supported: bool = True
    message: str = ''
    streak_days: int | None = None

    def public(self) -> dict[str, Any]:
        return {
            'ok': self.ok,
            'todayCheckedIn': self.today_checked_in,
            'supported': self.supported,
            'message': self.message,
            'streakDays': self.streak_days,
        }


@dataclass(frozen=True, slots=True)
class ActivityResult:
    status: str  # ok | skipped | failed
    message: str = ''

    @property
    def ok(self) -> bool:
        return self.status in ('ok', 'skipped')

    def public(self) -> dict[str, Any]:
        return {'status': self.status, 'message': self.message}


@dataclass(frozen=True, slots=True)
class GrowthTier:
    tier: str
    days: int
    credit: int = 0
    chances: int = 0


@dataclass(frozen=True, slots=True)
class GrowthState:
    ok: bool
    days: int = 0
    tiers: tuple[GrowthTier, ...] = ()
    claimed: dict[str, bool] = field(default_factory=dict)
    message: str = ''

    def eligible_tier(self) -> GrowthTier | None:
        """挑「达标且本月未领」的最高档；无则 None（正常态）。"""
        best: GrowthTier | None = None
        for tier in self.tiers:
            if self.days >= tier.days and not self.claimed.get(tier.tier, False):
                if best is None or tier.days > best.days:
                    best = tier
        return best


@dataclass(frozen=True, slots=True)
class GrowthRedeemResult:
    status: str  # ok | already | not_eligible | skipped | failed
    tier: str = ''
    credit_granted: int = 0
    message: str = ''

    @property
    def ok(self) -> bool:
        return self.status in ('ok', 'already', 'not_eligible', 'skipped')

    def public(self) -> dict[str, Any]:
        return {
            'status': self.status,
            'tier': self.tier,
            'creditGranted': self.credit_granted,
            'message': self.message,
        }


def _default_tiers() -> tuple[GrowthTier, ...]:
    # 上游 `redemption_status.tiers` 缺失时的兜底（SPA 同构：7d/14d/28d）
    return (GrowthTier('7d', 7), GrowthTier('14d', 14), GrowthTier('28d', 28))


def _has_keyword(message: str, keywords: tuple[str, ...]) -> bool:
    lowered = message.lower()
    return any(keyword in lowered for keyword in keywords)


def _truthy(value: Any) -> bool:
    """上游布尔字段兼容：true / 1 / "true" / "yes" 都算真。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'y', 'on')
    return False


class CheckinClient:
    def __init__(self, settings: Settings, auth: AuthClient | None = None) -> None:
        self.settings = settings
        self._auth = auth

    @property
    def auth(self) -> AuthClient:
        if self._auth is None:
            self._auth = AuthClient(self.settings)
        return self._auth

    # ── 签到 ─────────────────────────────────────────────
    async def daily_checkin(self, variant: str, secrets: dict[str, Any]) -> CheckinResult:
        if variant != realm.CN:
            # 国际版无签到体系：不发任何请求（参考实现同样在入口短路）
            return CheckinResult('skipped', '国际版无签到体系，已跳过')
        if not str(secrets.get('access_token') or ''):
            return CheckinResult('failed', '账号缺少 accessToken')

        headers = realm.billing_headers(variant, secrets)
        response = None
        for path in realm.billing_paths(variant, 'daily-checkin'):
            try:
                response = await self.auth.request(
                    'POST', f'{realm.billing_base(variant)}{path}', json={}, headers=headers
                )
            except UpstreamError as exc:
                return CheckinResult('failed', exc.message)
            if response.status_code != 404:  # 只有 404 才换下一个候选路径
                break
        if response is None:  # pragma: no cover - billing_paths 永不为空
            return CheckinResult('failed', '没有可用的签到路径')

        code, _data = envelope(response)
        message = _response_message(response, code)
        if code in (0, 200):
            return CheckinResult('ok', '签到成功', code)
        if _has_keyword(message, _FAILURE_KEYWORDS) and not _has_keyword(message, _ALREADY_KEYWORDS):
            return CheckinResult('failed', message or f'签到失败（code={code}）', code)
        if code == ALREADY_CHECKIN_CODE or _has_keyword(message, _ALREADY_KEYWORDS):
            # 幂等：今日已签到属正常，不报错、不改变任何状态
            return CheckinResult('already', message or '今日已签到', code)
        if _has_keyword(message, _INACTIVE_KEYWORDS):
            return CheckinResult('skipped', message, code)
        return CheckinResult('failed', message or f'签到失败（code={code}）', code)

    async def checkin_status(self, variant: str, secrets: dict[str, Any]) -> CheckinStatus:
        """查询今日是否已签到：先 `checkin-activity-status`，404 才回落 `checkin-status`。

        只读；不写库、不签到。国际版没有签到体系，直接返回 `supported=False`，
        绝不发请求。
        """
        if variant != realm.CN:
            return CheckinStatus(True, supported=False, message='国际版无签到体系')
        if not str(secrets.get('access_token') or ''):
            return CheckinStatus(False, message='账号缺少 accessToken')

        headers = realm.billing_headers(variant, secrets)
        response = None
        for kind in ('checkin-activity-status', 'checkin-status'):
            for path in realm.billing_paths(variant, kind):
                try:
                    response = await self.auth.request(
                        'POST',
                        f'{realm.billing_base(variant)}{path}',
                        json={},
                        headers=headers,
                    )
                except UpstreamError as exc:
                    return CheckinStatus(False, message=exc.message)
                if response.status_code != 404:
                    break
            if response is not None and response.status_code != 404:
                break
        if response is None:  # pragma: no cover - 路径候选永不为空
            return CheckinStatus(False, message='没有可用的签到状态路径')

        code, data = envelope(response)
        payload = data if isinstance(data, dict) else {}
        if code not in (0, 200):
            return CheckinStatus(
                False,
                message=_response_message(response, code) or f'签到状态查询失败（code={code}）',
            )

        today = _truthy(
            payload.get('today_checked_in', payload.get('todayCheckedIn', payload.get('checked_in_today')))
        )
        streak = payload.get('streak')
        if isinstance(streak, dict):
            streak = streak.get('days')
        streak_days = int(streak) if isinstance(streak, (int, float)) and not isinstance(streak, bool) else None
        return CheckinStatus(True, today_checked_in=today, streak_days=streak_days)

    # ── 活跃上报 ─────────────────────────────────────────
    async def report_activity(self, variant: str, secrets: dict[str, Any]) -> ActivityResult:
        uid = str(secrets.get('uid') or '')
        if not uid:
            return ActivityResult('failed', '账号缺少 uid，无法上报活跃（事件必须带 userId）')
        if not str(secrets.get('access_token') or ''):
            return ActivityResult('failed', '账号缺少 accessToken')

        event = activity_event(uid)
        headers = realm.billing_headers(variant, secrets)
        try:
            response = await self.auth.request(
                'POST',
                f'{realm.billing_base(variant)}{REPORT_PATH}',
                json=[event],  # 上游要数组形态
                headers=headers,
            )
        except UpstreamError as exc:
            return ActivityResult('failed', exc.message)
        code, _data = envelope(response)
        if code in (0, 200):
            return ActivityResult('ok', '活跃上报成功')
        return ActivityResult('failed', _response_message(response, code) or f'活跃上报失败（code={code}）')

    # ── 成长任务（连登）─────────────────────────────────
    async def growth_state(self, variant: str, secrets: dict[str, Any]) -> GrowthState:
        if variant != realm.CN:
            return GrowthState(False, message='国际版成长任务不可用，已跳过')
        headers = realm.billing_headers(variant, secrets)
        try:
            response = await self.auth.request(
                'GET', f'{realm.chat_base(variant)}{GROWTH_STREAK_PATH}', headers=headers
            )
        except UpstreamError as exc:
            return GrowthState(False, message=exc.message)
        code, data = envelope(response)
        payload = data if isinstance(data, dict) else {}
        if code not in (0, 200) or not payload:
            return GrowthState(False, message=_response_message(response, code) or f'连登状态查询失败（code={code}）')

        streak = payload.get('streak') if isinstance(payload.get('streak'), dict) else {}
        days = streak.get('days')
        days = int(days) if isinstance(days, (int, float)) and not isinstance(days, bool) else 0
        status = payload.get('redemption_status') if isinstance(payload.get('redemption_status'), dict) else {}
        tiers: list[GrowthTier] = []
        raw_tiers = status.get('tiers')
        if isinstance(raw_tiers, list) and raw_tiers:
            for item in raw_tiers:
                if not isinstance(item, dict):
                    continue
                tier = str(item.get('tier') or '')
                tier_days = item.get('days')
                if not tier or not isinstance(tier_days, (int, float)) or isinstance(tier_days, bool):
                    continue
                tiers.append(
                    GrowthTier(
                        tier=tier,
                        days=int(tier_days),
                        credit=int(item.get('credit') or 0),
                        chances=int(item.get('chances') or 0),
                    )
                )
        if not tiers:
            tiers = list(_default_tiers())
        claimed = {
            '7d': str(status.get('tier_7d_status') or '') == 'claimed',
            '14d': str(status.get('tier_14d_status') or '') == 'claimed',
            '28d': str(status.get('tier_28d_status') or '') == 'claimed',
        }
        return GrowthState(True, days=days, tiers=tuple(tiers), claimed=claimed, message=f'连登 {days} 天')

    async def growth_redeem(
        self,
        variant: str,
        secrets: dict[str, Any],
        tier: str,
    ) -> GrowthRedeemResult:
        if variant != realm.CN:
            return GrowthRedeemResult('skipped', tier=tier, message='国际版成长任务不可用，已跳过')
        if not tier:
            return GrowthRedeemResult('skipped', tier=tier, message='没有可兑换的档位')
        headers = realm.billing_headers(variant, secrets)
        body = {'tier': tier, 'client_token': f'redeem-{tier}-{uuid.uuid4().hex}'}
        try:
            response = await self.auth.request(
                'POST', f'{realm.chat_base(variant)}{GROWTH_REDEEM_PATH}', json=body, headers=headers
            )
        except UpstreamError as exc:
            return GrowthRedeemResult('failed', tier=tier, message=exc.message)

        code, data = envelope(response)
        message = _response_message(response, code)
        if code in (0, 200):
            payload = data if isinstance(data, dict) else {}
            granted = payload.get('credit_granted')
            granted = int(granted) if isinstance(granted, (int, float)) and not isinstance(granted, bool) else 0
            return GrowthRedeemResult('ok', tier=tier, credit_granted=granted, message='连登奖励已领取')
        if response.status_code in (403, 409) or _has_keyword(message, _ALREADY_KEYWORDS):
            return GrowthRedeemResult('already', tier=tier, message=message or '本月已领取')
        if _has_keyword(message, _NOT_ENOUGH_KEYWORDS):
            return GrowthRedeemResult('not_eligible', tier=tier, message=message)
        return GrowthRedeemResult('failed', tier=tier, message=message or f'兑换失败（code={code}）')


def _response_message(response: Any, code: int) -> str:
    """从腾讯信封里取人读消息；**只取 msg/message 文本**，绝不回显整个响应。"""
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应按状态码描述
        return '' if code in (0, 200) else f'HTTP {response.status_code}'
    if isinstance(payload, dict):
        for key in ('msg', 'message', 'errorMessage', 'error'):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return scrub(value.strip())[:300]
    return '' if code in (0, 200) else f'code={code}'


def activity_event(uid: str, *, now_ms: int | None = None, conversation_id: str | None = None) -> dict[str, Any]:
    """官方客户端 `chat_request_send` 事件完整形状（字段别精简，防上游加严）。

    `userId` 必填：缺失时上游 200 但静默丢弃（参考实现实测）。
    """
    stamp = int(time.time() * 1000) if now_ms is None else int(now_ms)
    cid = conversation_id or f'ofa-{stamp}'
    return {
        'eventCode': 'chat_request_send',
        'timestamp': stamp,
        'reportDelay': 0,
        'mode': 'craft',
        'conversationId': cid,
        'requestId': f'{cid}-r1',
        'inputLength': 12,
        'requestModelId': 'deepseek-v4-flash',
        'requestModelName': 'DeepSeek V4 Flash',
        'isPlan': False,
        'isAutoExecuteTerminal': False,
        'isAutoModify': False,
        'codebaseEnable': False,
        'maxToken': 0,
        'maxSteps': 0,
        'temperature': 0,
        'maxRetries': 0,
        'mentionContexts': [],
        'knowledgeId': [],
        'knowledgeName': [],
        'codebaseId': '',
        'mentionContextCount': 0,
        'command': '',
        'expertId': '',
        'recommendId': '',
        'skillId': '',
        'skillCount': 0,
        'totalCount': 0,
        'fileUri': '',
        'presentAt': stamp,
        'traceId': '',
        'rootRequestId': cid,
        'parentConversationId': cid,
        'agentName': 'default',
        'agentType': 'conversation',
        'userId': uid,
    }
