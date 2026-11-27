"""自动轮换：按积分策略把 CodeBuddy CLI 的默认账号切到“最优账号”。

策略（纯函数 `select_candidate`，便于单测）：
- 候选 = `status == 'active'`（`need_relogin` / `disabled` / `expired` 一律排除）且积分 > 0；
- `soonest`：最近过期时间最早者优先（要求有 `soonestExpireAt`）；
- `richest`：剩余积分最大者优先；
- 并列一律取 `createdAt` 更早的（再按 id 稳定排序）。

执行（`RotateService.run`）：
1. 先用现有 credits 服务核对候选积分（默认 60s 缓存，不额外 force）；
2. 探测 CLI 运行态：默认有活跃会话就跳过（不杀进程）；`autoRotate.switchWhenRunning=true`
   时照常换号，`restart=false`，只让新会话使用新账号，运行中的会话继续持旧 token；
3. 解密凭据 → 构造 sidecar `/switch`（target=cli）→ 轮询任务；
4. `restartRequired=true` 照常记 `done`，只在结果里标记；
5. 每次运行写一条 `checkin_logs(kind='rotate')`（无候选时无账号可挂，见下方说明）。

`checkin_logs.account_id` 是 NOT NULL + 外键，因此「没有候选账号」这一轮只能进
应用日志与 job 结果，不能写签到日志——这是 schema 约束，不是静默失败。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Iterable, Mapping

from ..config import Settings
from ..jobs import JobService
from ..security import dpapi
from ..sidecar.client import SidecarClient, SidecarError
from ..sidecar.payload import build_switch_payload
from ..sidecar.poll import (
    SidecarJobError as SidecarPollError,
    SidecarJobTimeout,
    poll_job,
)
from ..sidecar.supervisor import SidecarSupervisor
from ..settings_store import SettingsStore
from ..tencent.credits import CreditsService
from .store import AccountStore

log = logging.getLogger(__name__)

KIND_ROTATE = 'rotate'
ROTATE_JOB_TYPE = 'rotate.run'
CLI_TARGET = 'cli'
ROTATE_STRATEGIES = ('soonest', 'richest')


class RotateError(Exception):
    """轮换失败（由 job 层落成 error 对象：code/message/details）。"""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def select_candidate(accounts: Iterable[Mapping[str, Any]], strategy: str) -> dict[str, Any]:
    """按策略挑选目标账号。纯函数：只读 Account DTO，不碰 DB / 网络。"""
    if strategy not in ROTATE_STRATEGIES:
        raise ValueError(f'未知轮换策略：{strategy}')
    considered = list(accounts)
    scored: list[tuple[Mapping[str, Any], float, str]] = []
    for item in considered:
        if item.get('status') != 'active':
            continue
        credits = item.get('credits') if isinstance(item.get('credits'), dict) else {}
        remaining = credits.get('remaining')
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
            continue
        if remaining <= 0:
            continue
        soonest = credits.get('soonestExpireAt')
        if strategy == 'soonest' and not soonest:
            continue
        scored.append((item, float(remaining), str(soonest or '')))

    if not scored:
        return {
            'ok': False,
            'code': 'no_candidate',
            'message': '没有可用候选账号（需 active 且积分 > 0）',
            'details': {'strategy': strategy, 'considered': len(considered)},
        }

    def created_at(entry: tuple[Mapping[str, Any], float, str]) -> str:
        return str(entry[0].get('createdAt') or '')

    if strategy == 'soonest':
        scored.sort(key=lambda entry: (entry[2], created_at(entry), str(entry[0].get('id') or '')))
    else:
        scored.sort(key=lambda entry: (-entry[1], created_at(entry), str(entry[0].get('id') or '')))
    chosen, remaining, soonest = scored[0]
    return {
        'ok': True,
        'account': chosen,
        'strategy': strategy,
        'remaining': remaining,
        'soonestExpireAt': soonest or None,
        'considered': len(considered),
        'candidates': len(scored),
    }


class RotateService:
    def __init__(
        self,
        store: AccountStore,
        settings: Settings,
        settings_store: SettingsStore,
        credits: CreditsService,
        jobs: JobService,
        sidecar: SidecarClient,
        supervisor: SidecarSupervisor | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.settings_store = settings_store
        self.credits = credits
        self.jobs = jobs
        self.sidecar = sidecar
        self.supervisor = supervisor

    # ── 状态 ─────────────────────────────────────────────
    def status(self, *, next_run_at: str | None = None) -> dict[str, Any]:
        cfg = self.settings_store.auto_rotate()
        last = self.jobs.latest_by_type(ROTATE_JOB_TYPE)
        last_run_at: str | None = None
        last_result: dict[str, Any] | None = None
        if last is not None:
            last_run_at = last.get('updatedAt')
            if last.get('status') == 'done':
                last_result = last.get('result') or {}
            else:
                last_result = {'status': last.get('status'), 'error': last.get('error')}
        return {
            'enabled': cfg.enabled,
            'strategy': cfg.strategy,
            'lastRunAt': last_run_at,
            'lastResult': last_result,
            'nextRunAt': next_run_at,
        }

    # ── 执行 ─────────────────────────────────────────────
    async def run(self, handle: Any = None, *, source: str = 'manual') -> dict[str, Any]:
        started = time.monotonic()
        cfg = self.settings_store.auto_rotate()
        if cfg.target != CLI_TARGET:
            raise RotateError('invalid_request', f'自动轮换目前只支持 target={CLI_TARGET}')
        if self.supervisor is not None:
            await self.supervisor.ensure_ready()

        active_ids = [item['id'] for item in self.store.list_public() if item['status'] == 'active']
        if handle is not None:
            handle.set_total(max(1, len(active_ids)))
        credits_stats = await self._refresh_credits(active_ids, handle)

        selection = select_candidate(self.store.list_public(), cfg.strategy)
        if not selection['ok']:
            log.info('自动轮换跳过：%s（strategy=%s）', selection['message'], cfg.strategy)
            return {
                'status': 'skipped',
                'reason': selection['code'],
                'message': selection['message'],
                'strategy': cfg.strategy,
                'source': source,
                'credits': credits_stats,
                'durationMs': int((time.monotonic() - started) * 1000),
            }

        account = selection['account']
        summary = _account_summary(account)
        if handle is not None:
            handle.set_progress(min(handle.total, 50), '检查 CLI 会话')

        # CLI 有活跃会话：跳过本轮，绝不杀进程
        try:
            clients_payload = await self.sidecar.clients()
        except SidecarError as exc:
            self._log(account['id'], 'failed', f'CLI 状态探测失败：{exc.message}')
            raise RotateError(exc.code, exc.message, exc.details) from None
        cli = _find_client(clients_payload, CLI_TARGET)
        live_session = bool(cli is not None and cli.get('running') is True)
        if live_session and not cfg.switch_when_running:
            message = 'CLI 有活跃会话，跳过本轮（可在设置里开启“运行中也换号”）'
            self._log(account['id'], 'skipped', message)
            return {
                'status': 'skipped',
                'reason': 'cli_session_active',
                'message': message,
                'account': summary,
                'strategy': cfg.strategy,
                'source': source,
                'credits': credits_stats,
                'durationMs': int((time.monotonic() - started) * 1000),
            }
        if handle is not None and live_session:
            handle.set_progress(min(handle.total, 60), 'CLI 运行中，按设置继续换号（不重启）')

        # 解密凭据（只在内存）→ sidecar /switch target=cli
        row = self.store.get_row(account['id'])
        if row is None:
            self._log(account['id'], 'failed', '账号已不存在')
            raise RotateError('account_not_found', '账号已不存在')
        try:
            secrets = self.store.get_secrets(account['id']) or {}
        except dpapi.NotSupported as exc:
            self._log(account['id'], 'failed', str(exc))
            raise RotateError('not_supported', str(exc)) from None
        except dpapi.DpapiError as exc:
            message = f'凭据解密失败：{type(exc).__name__}'
            self._log(account['id'], 'failed', message)
            raise RotateError('dpapi_error', message) from None
        try:
            body = build_switch_payload(row, secrets, target=CLI_TARGET, restart=not live_session)
        except ValueError as exc:
            self._log(account['id'], 'failed', str(exc))
            raise RotateError('missing_token', str(exc)) from None

        try:
            sidecar_job_id = await self.sidecar.start_switch(body)
        except SidecarError as exc:
            self._log(account['id'], 'failed', f'切号失败：{exc.message}')
            raise RotateError(exc.code, exc.message, exc.details) from None

        def on_progress(job: dict[str, Any]) -> None:
            if handle is None:
                return
            total = job.get('progress')
            if isinstance(total, (int, float)) and not isinstance(total, bool):
                handle.set_progress(min(handle.total, 50 + int(total) // 2), str(job.get('message') or ''))

        try:
            job = await poll_job(
                self.sidecar,
                sidecar_job_id,
                timeout=float(self.settings.switch_timeout_sec),
                interval=float(self.settings.switch_poll_sec),
                on_progress=on_progress,
            )
        except SidecarJobTimeout as exc:
            self._log(account['id'], 'failed', exc.message)
            raise RotateError('switch_timeout', exc.message) from None
        except SidecarPollError as exc:
            self._log(account['id'], 'failed', exc.message)
            raise RotateError(exc.code, exc.message, exc.details) from None

        inner = job.get('result') if isinstance(job.get('result'), dict) else {}
        restart_required = bool(inner.get('restartRequired')) if isinstance(inner, dict) else False
        message = '已切换 CLI 默认账号'
        if live_session:
            message += '（未重启，当前会话仍持旧 token）'
        elif restart_required:
            message += '（CLI 需重启后生效）'
        self._log(account['id'], 'ok', message)
        if handle is not None:
            handle.set_progress(handle.total, '完成')

        log.info(
            '自动轮换完成 account=%s strategy=%s restartRequired=%s',
            account['id'],
            cfg.strategy,
            restart_required,
        )
        return {
            'status': 'done',
            'reason': 'switched',
            'message': message,
            'account': summary,
            'strategy': cfg.strategy,
            'source': source,
            'sidecarJobId': sidecar_job_id,
            'restartRequired': restart_required,
            'liveSessionActive': live_session,
            'sidecar': job,
            'credits': credits_stats,
            'durationMs': int((time.monotonic() - started) * 1000),
        }

    # ── 内部 ─────────────────────────────────────────────
    async def _refresh_credits(self, account_ids: list[str], handle: Any) -> dict[str, int]:
        """用现有积分服务核对余额（默认 60s 缓存；失败保留旧值，不阻断轮换）。"""
        refreshed = 0
        failed = 0
        total = max(1, len(account_ids))
        for index, account_id in enumerate(account_ids, start=1):
            try:
                result = await self.credits.refresh(account_id)
            except Exception:  # noqa: BLE001 - 单账号异常不能拖垮轮换
                failed += 1
                log.warning('轮换前积分核对异常 account=%s', account_id)
            else:
                if result.get('ok'):
                    refreshed += 1
                else:
                    failed += 1
            if handle is not None:
                handle.set_progress(min(40, int(index * 40 / total)), f'核对积分 {index}/{total}')
        return {'checked': len(account_ids), 'refreshed': refreshed, 'failed': failed}

    def _log(self, account_id: str, status: str, message: str) -> None:
        try:
            self.store.add_checkin_log(account_id, KIND_ROTATE, status, message)
        except Exception:  # noqa: BLE001 - 日志写失败不能掩盖轮换结论
            log.warning('轮换日志写入失败 account=%s', account_id)


def _account_summary(account: Mapping[str, Any]) -> dict[str, Any]:
    credits = account.get('credits') if isinstance(account.get('credits'), dict) else {}
    return {
        'id': account.get('id'),
        'variant': account.get('variant'),
        'nickname': account.get('nickname') or '',
        'uidMasked': account.get('uidMasked') or '',
        'remaining': credits.get('remaining'),
        'soonestExpireAt': credits.get('soonestExpireAt'),
    }


def _find_client(payload: Mapping[str, Any], target: str) -> dict[str, Any] | None:
    clients = payload.get('clients') if isinstance(payload, dict) else None
    if not isinstance(clients, list):
        return None
    for item in clients:
        if isinstance(item, dict) and item.get('target') == target:
            return item
    return None
