"""账号相关端点（契约第 2 节）。

性能：`GET /api/accounts` 只读 DB 快照 —— 单表单查询、不解密凭据、不打外部请求。
积分刷新一律「立即返回 202 + jobId」，真正查询在任务里跑。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ..ids import now_iso
from ..models import (
    Account,
    AccountRenameRequest,
    AccountsImportRequest,
    TokenAccountRequest,
    AccountsResponse,
    DeleteAccountResponse,
    JobAccepted,
)
from ..accounts.transfer import (
    MAX_IMPORT_ACCOUNTS,
    AccountTransferService,
    TokenAccountService,
    TokenImportError,
)
from ..runtime import Runtime
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/accounts', tags=['accounts'])


def _single_account_runner(runtime: Runtime, account_id: str):
    """单个账号的积分刷新任务体。"""

    async def runner(handle) -> dict[str, Any]:  # noqa: ANN001 - JobHandle
        handle.set_total(1)
        handle.enter_account(account_id)
        try:
            result = await runtime.credits.refresh(account_id)
        finally:
            handle.exit_account(account_id)
        handle.set_progress(1, '完成')
        ok = bool(result.get('ok'))
        return {'accounts': [result], 'ok': 1 if ok else 0, 'failed': 0 if ok else 1}

    return runner


def _all_accounts_runner(runtime: Runtime, accounts: list[dict[str, Any]]):
    """全部账号的积分刷新任务体：串行执行，total=账号数。"""

    async def runner(handle) -> dict[str, Any]:  # noqa: ANN001 - JobHandle
        total = len(accounts)
        handle.set_total(total)
        results: list[dict[str, Any]] = []
        for index, account in enumerate(accounts, start=1):
            handle.enter_account(account['id'])
            try:
                result = await runtime.credits.refresh(account['id'])
            finally:
                handle.exit_account(account['id'])
            results.append(result)
            handle.set_progress(index, f'{index}/{total}')
        ok = sum(1 for item in results if item.get('ok'))
        return {'accounts': results, 'ok': ok, 'failed': total - ok}

    return runner


@router.get('', response_model=AccountsResponse)
def list_accounts(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    return {'accounts': runtime.store.list_public(), 'snapshotAt': now_iso()}


@router.post('/credits/refresh', response_model=JobAccepted)
async def refresh_all_credits(runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    accounts = runtime.store.list_public()
    job_id, created = runtime.jobs.submit(
        'credits.refresh',
        _all_accounts_runner(runtime, accounts),
        dedupe_key='credits.refresh:all',
        total=len(accounts),
        accounts=[account['id'] for account in accounts],
    )
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})


@router.get('/export')
def export_accounts(
    includeSecrets: bool = False,  # noqa: N803 - 契约字段名
    confirm: bool = False,
    accountId: str | None = None,  # noqa: N803 - 契约字段名
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """导出账号。默认仅元数据；带 secrets 必须 `confirm=true`（等同明文密码）。"""
    if includeSecrets and not confirm:
        raise ApiError(
            400,
            'confirm_required',
            '导出 secrets 等同明文密码，必须同时传 confirm=true；仅限本机保存',
        )
    if accountId and runtime.store.get_public(accountId) is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    return AccountTransferService(runtime.store).export_accounts(
        include_secrets=includeSecrets, account_id=accountId
    )


@router.post('/token')
def import_token_account(
    payload: TokenAccountRequest,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """把官方 CODEBUDDY_AUTH_TOKEN（JWT）直接保存为账号（仅 accessToken，无 refreshToken）。"""
    try:
        return TokenAccountService(runtime.store).import_token(
            payload.token, variant=payload.variant, nickname=payload.nickname
        )
    except TokenImportError as exc:
        raise ApiError(422, exc.code, exc.message) from None


@router.post('/import')
def import_accounts(
    payload: AccountsImportRequest,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """导入账号（默认 dry-run）。apply 时走 upsert_login，单次最多 500 条。"""
    if len(payload.accounts) > MAX_IMPORT_ACCOUNTS:
        raise ApiError(
            422,
            'invalid_request',
            f'单次最多导入 {MAX_IMPORT_ACCOUNTS} 个账号（收到 {len(payload.accounts)}）',
        )
    return AccountTransferService(runtime.store).import_accounts(
        payload.accounts,
        dry_run=payload.dryRun,
        overwrite=payload.overwrite,
    )


@router.get('/{account_id}', response_model=Account)
def get_account(account_id: str, runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    account = runtime.store.get_public(account_id)
    if account is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    return account


@router.patch('/{account_id}', response_model=Account)
def rename_account(
    account_id: str,
    payload: AccountRenameRequest,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """改昵称：1..40 字符（去首尾空白），写库并留 audit。"""
    nickname = payload.nickname.strip()
    if not 1 <= len(nickname) <= 40:
        raise ApiError(422, 'invalid_request', '昵称长度必须在 1..40 个字符之间（去空白后）')
    if not runtime.store.rename(account_id, nickname):
        raise ApiError(404, 'account_not_found', '账号不存在')
    runtime.store.audit('account.rename', target=account_id, detail={'nickname': nickname})
    account = runtime.store.get_public(account_id)
    if account is None:  # pragma: no cover - rename 成功即存在
        raise ApiError(404, 'account_not_found', '账号不存在')
    return account


@router.get('/{account_id}/credits/history')
def credit_history(
    account_id: str,
    days: int = Query(default=30, ge=1, le=3650),
    limit: int = Query(default=1000, ge=1, le=1000),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """积分历史（credits 事件/快照 + 今日/本周/本月消耗）。"""
    if runtime.store.get_row(account_id) is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    return runtime.store.credit_history(account_id, days=days, limit=limit)


@router.delete('/{account_id}', response_model=DeleteAccountResponse)
def delete_account(account_id: str, runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    if runtime.store.get_row(account_id) is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    if runtime.jobs.is_account_busy(account_id):
        raise ApiError(409, 'account_busy', '账号有进行中的任务，稍后再试')
    if not runtime.store.delete(account_id):
        raise ApiError(404, 'account_not_found', '账号不存在')
    runtime.store.audit('account.delete', target=account_id)
    runtime.credits.invalidate(account_id)
    runtime.locks.purge(account_id)
    return {'deleted': True, 'id': account_id}


@router.post('/{account_id}/credits/refresh', response_model=JobAccepted)
async def refresh_account_credits(account_id: str, runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    if runtime.store.get_row(account_id) is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    job_id, created = runtime.jobs.submit(
        'credits.refresh',
        _single_account_runner(runtime, account_id),
        dedupe_key=f'credits.refresh:{account_id}',
        total=1,
        accounts=[account_id],
    )
    return JSONResponse(status_code=202 if created else 200, content={'jobId': job_id})
