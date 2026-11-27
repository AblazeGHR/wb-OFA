"""签到/活跃任务端点与留痕查询。

- `POST /api/accounts/{id}/checkin` → 202 + jobId（同账号已有任务时 200 复用）
- `POST /api/accounts/checkin` → 202 + jobId（全账号，total=账号数）
- `GET  /api/checkin/logs?accountId=&limit=` → 最近的 checkin_logs
- `GET  /api/checkin/status?probe=` → 今日签到状态；probe=true 时实时问上游
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ..ids import now_iso
from ..models import CheckinLogsResponse, CheckinStatusResponse, JobAccepted
from ..runtime import Runtime
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(tags=['checkin'])

# 注意：`/accounts/checkin` 与 `/accounts/{account_id}/checkin` 段数不同，不会互相吞掉。


@router.post('/accounts/checkin', response_model=JobAccepted)
async def checkin_all(runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    job_id, created = runtime.tasks.submit_checkin(None)
    if job_id is None:  # pragma: no cover - 全账号任务总会建 job（哪怕 0 个账号）
        raise ApiError(409, 'account_busy', '无法提交签到任务')
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})


@router.get('/checkin/logs', response_model=CheckinLogsResponse)
def checkin_logs(
    accountId: str | None = Query(default=None),  # noqa: N803 - 契约字段名
    limit: int = Query(default=50, ge=1, le=500),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {'logs': runtime.store.list_checkin_logs(accountId, limit)}


@router.get('/checkin/status', response_model=CheckinStatusResponse)
async def checkin_status(
    probe: bool = Query(default=False, description='true 时实时查询上游（只读，不发签到）'),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """今日签到状态。

    默认读本地 `last_checkin_at`（零上游请求，页面秒开）；`probe=true` 时并发
    查询每个国内版账号的上游状态——这样「用 wb-switch/客户端签过、OFA 没记录」
    也能正确显示已签到，并把结果回写本地。
    """
    accounts = runtime.store.list_public()
    entries: dict[str, dict[str, Any]] = {}
    for account in accounts:
        is_cn = account['variant'] == 'cn'
        entries[account['id']] = {
            'accountId': account['id'],
            'variant': account['variant'],
            'checkedInToday': bool(account.get('checkedInToday')),
            'supported': is_cn,
            'source': 'local',
            'message': '' if is_cn else '国际版无签到体系',
        }

    if not probe:
        return {'accounts': list(entries.values()), 'probedAt': None}

    targets = [
        account
        for account in accounts
        if account['variant'] == 'cn' and account['status'] != 'disabled'
    ]

    async def probe_one(account: dict[str, Any]) -> None:
        entry = entries[account['id']]
        try:
            secrets = runtime.store.get_secrets(account['id']) or {}
            status = await runtime.checkin.client.checkin_status('cn', secrets)
        except Exception as exc:  # noqa: BLE001 - 单个账号失败不影响其它账号
            entry['message'] = f'状态查询异常：{type(exc).__name__}'
            return
        entry.update(
            checkedInToday=bool(status.today_checked_in) if status.ok else entry['checkedInToday'],
            supported=status.supported,
            source='upstream',
            message=status.message,
        )
        if status.ok and status.today_checked_in and not account.get('checkedInToday'):
            runtime.store.mark_checked_in(account['id'])
        elif status.ok and not status.today_checked_in and account.get('checkedInToday'):
            # 上游明确说今天没签：清掉本地错误记录，避免列表继续显示“已签到”。
            runtime.store.clear_checked_in(account['id'])

    if targets:
        await asyncio.gather(*(probe_one(account) for account in targets))
    return {'accounts': list(entries.values()), 'probedAt': now_iso()}


@router.post('/accounts/{account_id}/checkin', response_model=JobAccepted)
async def checkin_one(account_id: str, runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    if runtime.store.get_row(account_id) is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    job_id, created = runtime.tasks.submit_checkin(account_id)
    if job_id is None:  # pragma: no cover - 上面已判存在
        raise ApiError(404, 'account_not_found', '账号不存在')
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})
