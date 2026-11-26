"""签到 / 活跃上报 / 成长任务编排（单账号与全账号）。

一次账号运行 = 惰性续期 → 签到 → 活跃上报 + 成长任务 → 积分核对。
所有结果写 `checkin_logs`；积分变化由 `credits.refresh(reason=...)` 写 `credit_events`。

失败语义：
- 单个动作失败**不改变账号状态**（唯一例外是续期失败 → `need_relogin`，由 TokenRefresher 负责）；
- 国际版签到、国际版成长任务 = `skipped`，不算失败；
- 「今日已签到」「本月已领」= `already`，不算失败。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, Iterable

from ..config import Settings
from ..locks import AccountLocks
from ..tencent import realm
from ..tencent.checkin import ActivityResult, CheckinClient, CheckinResult, GrowthRedeemResult
from ..tencent.credits import CreditsService
from .refresh import TokenRefresher
from .store import AccountStore

log = logging.getLogger(__name__)

ALL_TASKS = ('checkin', 'active')


def normalize_tasks(tasks: Iterable[str] | None) -> tuple[str, ...]:
    if not tasks:
        return ALL_TASKS
    wanted = tuple(dict.fromkeys(str(item) for item in tasks))
    unknown = [item for item in wanted if item not in ALL_TASKS]
    if unknown:
        raise ValueError(f'未知任务：{", ".join(unknown)}')
    return wanted


class CheckinService:
    def __init__(
        self,
        store: AccountStore,
        settings: Settings,
        credits: CreditsService,
        refresher: TokenRefresher,
        client: CheckinClient | None = None,
        locks: AccountLocks | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.credits = credits
        self.refresher = refresher
        self.client = client or CheckinClient(settings)
        self.locks = locks

    # ── 单账号 ───────────────────────────────────────────
    async def run_account(
        self,
        account_id: str,
        *,
        tasks: Iterable[str] | None = None,
        source: str = 'manual',
    ) -> dict[str, Any]:
        wanted = normalize_tasks(tasks)
        async with self._account_guard(account_id):
            row = self.store.get_row(account_id)
            if row is None:
                return {
                    'accountId': account_id,
                    'ok': False,
                    'error': {'code': 'account_not_found', 'message': '账号不存在'},
                }
            variant = row['variant']
            previous_credits = row['credits_remaining']
            log.info('账号任务开始 account=%s tasks=%s source=%s', account_id, ','.join(wanted), source)

            refresh = await self.refresher.ensure_fresh(account_id)
            try:
                secrets = self.store.get_secrets(account_id) or {}
            except Exception as exc:  # noqa: BLE001 - 解密失败不崩整轮
                message = f'凭据解密失败：{type(exc).__name__}'
                self.store.add_checkin_log(account_id, 'checkin', 'failed', message)
                return {
                    'accountId': account_id,
                    'variant': variant,
                    'ok': False,
                    'refresh': refresh,
                    'error': {'code': 'dpapi_error', 'message': message},
                }

            result: dict[str, Any] = {
                'accountId': account_id,
                'variant': variant,
                'ok': True,
                'refresh': refresh,
                'checkin': None,
                'active': None,
                'credits': None,
            }
            if not refresh.get('ok', True):
                result['ok'] = False

            if 'checkin' in wanted:
                checkin = await self._run_checkin(account_id, variant, secrets)
                result['checkin'] = checkin
                if not checkin['ok']:
                    result['ok'] = False

            if 'active' in wanted:
                active = await self._run_active(account_id, variant, secrets)
                result['active'] = active
                if not active['ok']:
                    result['ok'] = False

            reason = 'checkin' if 'checkin' in wanted else 'active'
            result['credits'] = await self._record_credits(account_id, previous_credits, reason)
            log.info(
                '账号任务结束 account=%s ok=%s checkin=%s active=%s',
                account_id,
                result['ok'],
                (result['checkin'] or {}).get('status'),
                (result['active'] or {}).get('status'),
            )
            return result

    # ── 全账号 ───────────────────────────────────────────
    async def run_all(
        self,
        *,
        tasks: Iterable[str] | None = None,
        handle: Any = None,
        source: str = 'manual',
    ) -> dict[str, Any]:
        wanted = normalize_tasks(tasks)
        accounts = [item for item in self.store.list_public() if item['status'] != 'disabled']
        total = len(accounts)
        if handle is not None:
            handle.set_total(total)
        results: list[dict[str, Any]] = []
        for index, account in enumerate(accounts, start=1):
            if handle is not None:
                handle.enter_account(account['id'])
            try:
                results.append(await self.run_account(account['id'], tasks=wanted, source=source))
            finally:
                if handle is not None:
                    handle.exit_account(account['id'])
            if handle is not None:
                handle.set_progress(index, f'{index}/{total}')
        ok = sum(1 for item in results if item.get('ok'))
        skipped = sum(1 for item in results if _all_skipped(item))
        return {
            'accounts': results,
            'ok': ok,
            'failed': total - ok,
            'skipped': skipped,
            'total': total,
            'tasks': list(wanted),
        }

    # ── 动作 ─────────────────────────────────────────────
    async def _run_checkin(
        self,
        account_id: str,
        variant: str,
        secrets: dict[str, Any],
    ) -> dict[str, Any]:
        # 前置短路：先问上游「今天签过没」。已签到就不再发 POST（少一次写请求，
        # 也避免上游把重复签到记成异常）；状态查询失败则照常 POST，不阻断签到。
        if variant == realm.CN:
            probe = await self.client.checkin_status(variant, secrets)
            if probe.ok and probe.today_checked_in:
                message = probe.message or '今日已签到'
                self.store.add_checkin_log(account_id, 'checkin', 'already', message)
                self.store.mark_checked_in(account_id)
                return {
                    'status': 'already',
                    'message': message,
                    'ok': True,
                    'checkedInToday': True,
                }
        result: CheckinResult = await self.client.daily_checkin(variant, secrets)
        status = _log_status(result.status)
        self.store.add_checkin_log(account_id, 'checkin', status, result.message)
        # 成功与「今日已签到」都写 last_checkin_at：否则卡片永远显示“未签到”，
        # 也让「今日已签到」必须依赖一次额外的上游查询才能得出。
        if status in ('ok', 'already'):
            self.store.mark_checked_in(account_id)
        payload = result.public()
        payload['ok'] = result.ok
        payload['checkedInToday'] = status in ('ok', 'already')
        return payload

    async def _run_active(
        self,
        account_id: str,
        variant: str,
        secrets: dict[str, Any],
    ) -> dict[str, Any]:
        report: ActivityResult = await self.client.report_activity(variant, secrets)
        self.store.add_checkin_log(account_id, 'active', _log_status(report.status), report.message)
        payload: dict[str, Any] = {
            'status': report.status,
            'message': report.message,
            'ok': report.ok,
            'growth': None,
        }

        # 成长任务（连登奖励）只有国内版有可靠数据；国际版状态接口实测不可用。
        if variant != realm.CN:
            payload['growth'] = {'status': 'skipped', 'message': '国际版成长任务不可用'}
            return payload

        state = await self.client.growth_state(variant, secrets)
        if not state.ok:
            # 上报本身返回 ok，但连登回读失败：不能声称「已点亮」，把回读失败写清楚
            payload['growth'] = {'status': 'skipped', 'message': state.message}
            payload['message'] = f'{report.message}（连登回读失败：{state.message}）'
            return payload

        tier = state.eligible_tier()
        if tier is None:
            payload['growth'] = {
                'status': 'skipped',
                'days': state.days,
                'message': f'连登 {state.days} 天，无可兑换档位',
            }
            return payload

        redeem: GrowthRedeemResult = await self.client.growth_redeem(variant, secrets, tier.tier)
        self.store.add_checkin_log(account_id, 'active', _log_status(redeem.status), redeem.message)
        growth = redeem.public()
        growth['days'] = state.days
        growth['ok'] = redeem.ok
        payload['growth'] = growth
        if not redeem.ok:
            payload['ok'] = False
        return payload

    async def _record_credits(
        self,
        account_id: str,
        previous: int | None,
        reason: str,
    ) -> dict[str, Any]:
        """任务后核对一次积分：变化由 `store.save_credits` 写成 `credit_events(reason=...)`。"""
        try:
            result = await self.credits.refresh(account_id, force=True, reason=reason)
        except Exception as exc:  # noqa: BLE001 - 积分核对失败不影响签到结论
            log.warning('积分核对异常 account=%s err=%s', account_id, type(exc).__name__)
            return {'ok': False, 'reason': reason, 'error': {'code': 'internal_error', 'message': type(exc).__name__}}
        remaining = result.get('remaining')
        delta: int | None = None
        if (
            isinstance(remaining, (int, float))
            and not isinstance(remaining, bool)
            and isinstance(previous, (int, float))
            and not isinstance(previous, bool)
        ):
            delta = int(remaining) - int(previous)
        return {
            'ok': bool(result.get('ok')),
            'reason': reason,
            'remaining': remaining,
            'delta': delta,
            'error': result.get('error'),
        }

    # ── 工具 ─────────────────────────────────────────────
    def _account_guard(self, account_id: str):
        if self.locks is None:
            return _null_guard()
        return self.locks.hold(account_id)


def _log_status(status: str) -> str:
    """上游语义 → checkin_logs.status（ok|already|failed|skipped）。"""
    if status in ('ok', 'already', 'failed', 'skipped'):
        return status
    return 'failed'


def _all_skipped(result: dict[str, Any]) -> bool:
    actions = [result.get('checkin'), result.get('active')]
    present = [item for item in actions if isinstance(item, dict)]
    if not present:
        return False
    return all(item.get('status') == 'skipped' for item in present)


@asynccontextmanager
async def _null_guard():
    yield
