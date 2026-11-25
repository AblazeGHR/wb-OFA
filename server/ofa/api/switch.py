"""切号 / 客户端探测 / 会话代理：把 Web 与 sidecar 接起来。

安全边界（`docs/ARCHITECTURE.md` §4、sidecar README §5）：
- 账号凭据只在**请求内存**里解密，只发给 loopback 上的 sidecar，不写日志、不回显；
- 会话类接口只传 `accountId / variant / uid`（uid 从解密凭据取），**不传 token**；
- sidecar 不可用一律 503 `sidecar_unavailable`，绝不用假数据兜底。

契约（sidecar 6553f61，与 `sidecar/README.md` §2.5 对齐）：
- `GET  /sessions?client=&accountId=&uid=&variant=&roots=`
- `GET  /sessions/{client}/{id}?accountId=&uid=&variant=&roots=`
- `POST /sessions/copy` → 202 + jobId（type=session.copy，与切号共用一把闸门）
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ..models import (
    ClientsResponse,
    JobAccepted,
    SessionsClient,
    SessionsCopyRequest,
    SwitchRequest,
)
from ..runtime import Runtime
from ..security import dpapi
from ..sidecar.client import SidecarError
from .deps import get_runtime
from .errors import ApiError

log = logging.getLogger(__name__)

SWITCH_JOB_TYPE = 'switch.run'
SWITCH_DEDUPE_KEY = 'switch.run'
SESSION_COPY_JOB_TYPE = 'session.copy'
SESSION_COPY_DEDUPE_KEY = 'session.copy'

router = APIRouter(tags=['switch'])


class SidecarJobError(Exception):
    """sidecar 任务失败（带错误码/明细，由 job 层落成 error 对象）。"""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _raise_sidecar(exc: SidecarError, runtime: Runtime | None = None) -> None:
    """sidecar 错误 → 主服务错误体。"""
    if runtime is not None and exc.code == 'sidecar_unavailable':
        runtime.sidecar_supervisor.note_unavailable()
    raise ApiError(exc.http_status, exc.code, exc.message, exc.details) from None


def _account_secrets(runtime: Runtime, account_id: str) -> tuple[Any, dict[str, Any]]:
    row = runtime.store.get_row(account_id)
    if row is None:
        raise ApiError(404, 'account_not_found', '账号不存在')
    try:
        secrets = runtime.store.get_secrets(account_id) or {}
    except dpapi.NotSupported as exc:
        raise ApiError(501, 'not_supported', str(exc)) from None
    except dpapi.DpapiError as exc:
        raise ApiError(500, 'internal_error', f'凭据解密失败：{type(exc).__name__}') from None
    return row, secrets


def _profile(secrets: dict[str, Any]) -> dict[str, Any]:
    raw = secrets.get('raw') if isinstance(secrets.get('raw'), dict) else {}
    profile = raw.get('profile') if isinstance(raw.get('profile'), dict) else {}
    return profile


def _account_uid(secrets: dict[str, Any]) -> str:
    """客户端侧 uid：只从解密凭据取（DTO 里没有完整 uid）。"""
    return str(secrets.get('uid') or _profile(secrets).get('uid') or '')


def switch_payload(row: Any, secrets: dict[str, Any], request: SwitchRequest) -> dict[str, Any]:
    """构造 sidecar `POST /switch` 请求体（token 只在这里短暂出现）。"""
    token = str(secrets.get('access_token') or '')
    if not token:
        raise ApiError(422, 'invalid_request', '账号缺少 accessToken，请重新登录后再切号')

    profile = _profile(secrets)
    uid = _account_uid(secrets)
    domain = str(secrets.get('domain') or profile.get('domain') or '')

    account_obj: dict[str, Any] = {}
    for key in ('uid', 'nickname', 'email', 'enterpriseId', 'enterpriseName'):
        value = profile.get(key)
        if isinstance(value, str) and value and key not in account_obj:
            account_obj[key] = value
    if uid:
        account_obj['uid'] = uid
    if not account_obj.get('nickname'):
        account_obj['nickname'] = row['nickname'] or ''
    if row['enterprise_id'] and 'enterpriseId' not in account_obj:
        account_obj['enterpriseId'] = row['enterprise_id']

    auth_obj: dict[str, Any] = {'tokenType': 'Bearer'}
    if domain:
        auth_obj['domain'] = domain

    return {
        'target': request.target,
        'account': {
            'id': row['id'],
            'variant': row['variant'],
            'nickname': row['nickname'] or '',
            'accessToken': token,
            'refreshToken': str(secrets.get('refresh_token') or ''),
            'expiresAt': secrets.get('expires_at') or row['token_expires_at'],
            'raw': {'account': account_obj, 'auth': auth_obj},
        },
        'options': {
            'restart': bool(request.options.restart),
            # 当前 sidecar 忽略该字段（会话复制是独立接口）；透传但不声称完成
            'copySessions': bool(request.options.copySessions),
        },
    }


def _session_params(
    runtime: Runtime,
    client: SessionsClient,
    account_id: str,
    roots: str | None = None,
    *,
    include_client: bool = True,
) -> tuple[dict[str, Any], Any]:
    """组装会话接口的查询参数：uid/variant 只从解密凭据与账号行取。

    详情接口的 client 在路径里，查询串不再重复带（sidecar 会忽略，但日志里很吵）。
    """
    row, secrets = _account_secrets(runtime, account_id)
    uid = _account_uid(secrets)
    if client == 'ide' and not uid:
        raise ApiError(422, 'invalid_request', 'IDE 会话需要 uid：账号凭据里没有 uid，请重新登录')
    params: dict[str, Any] = {'accountId': row['id'], 'variant': row['variant']}
    if include_client:
        params['client'] = client
    if uid:
        params['uid'] = uid
    if roots:
        params['roots'] = roots
    return params, row


def _sidecar_job_runner(
    runtime: Runtime,
    sidecar_job_id: str,
    *,
    timeout_code: str,
    timeout_label: str,
    result_base: dict[str, Any],
):
    """轮询 sidecar 任务，把进度/结果/错误写回本地 job。"""

    async def runner(handle) -> dict[str, Any]:  # noqa: ANN001 - JobHandle
        deadline = time.monotonic() + float(runtime.settings.switch_timeout_sec)
        interval = max(0.05, float(runtime.settings.switch_poll_sec))
        while True:
            try:
                job = await runtime.sidecar.job(sidecar_job_id)
            except SidecarError as exc:
                code = 'sidecar_job_lost' if exc.code in ('job_not_found', 'not_found') else exc.code
                raise SidecarJobError(code, exc.message, exc.details) from None

            total = job.get('total')
            progress = job.get('progress')
            handle.set_total(int(total) if isinstance(total, (int, float)) else 100)
            handle.set_progress(
                int(progress) if isinstance(progress, (int, float)) else 0,
                str(job.get('message') or ''),
            )
            status = str(job.get('status') or '')
            if status == 'done':
                result = dict(result_base)
                result.update({'sidecarJobId': sidecar_job_id, 'sidecar': job})
                inner = job.get('result') if isinstance(job.get('result'), dict) else {}
                if 'linkSuggestion' in inner:
                    # 暂存返回给前端；关联关系落库在下一片（session-links）
                    result['linkSuggestion'] = inner['linkSuggestion']
                return result
            if status == 'error':
                error = job.get('error') if isinstance(job.get('error'), dict) else {}
                details = error.get('details') if isinstance(error.get('details'), dict) else {}
                raise SidecarJobError(
                    str(error.get('code') or 'sidecar_job_failed'),
                    str(error.get('message') or f'{timeout_label}失败'),
                    details,
                )
            if time.monotonic() >= deadline:
                raise SidecarJobError(
                    timeout_code,
                    f'{timeout_label}超过 {int(float(runtime.settings.switch_timeout_sec))}s 未完成',
                )
            await asyncio.sleep(interval)

    return runner


@router.get('/clients', response_model=ClientsResponse)
async def get_clients(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    await runtime.sidecar_supervisor.ensure_ready()
    try:
        payload = await runtime.sidecar.clients()
    except SidecarError as exc:
        _raise_sidecar(exc, runtime)
    clients = payload.get('clients')
    if not isinstance(clients, list):
        raise ApiError(502, 'sidecar_error', 'sidecar 返回的客户端列表格式异常')
    return {
        'clients': clients,
        'probedAt': payload.get('probedAt'),
        'sidecar': runtime.sidecar_status(),
    }


@router.post('/switch', response_model=JobAccepted)
async def start_switch(payload: SwitchRequest, runtime: Runtime = Depends(get_runtime)) -> JSONResponse:
    row, secrets = _account_secrets(runtime, payload.accountId)
    body = switch_payload(row, secrets, payload)

    if runtime.jobs.active_for(SWITCH_DEDUPE_KEY) is not None:
        raise ApiError(409, 'switch_in_progress', '已有切换任务在执行，请等待其结束后重试')

    await runtime.sidecar_supervisor.ensure_ready()
    try:
        sidecar_job_id = await runtime.sidecar.start_switch(body)
    except SidecarError as exc:
        _raise_sidecar(exc, runtime)

    job_id, created = runtime.jobs.submit(
        SWITCH_JOB_TYPE,
        _sidecar_job_runner(
            runtime,
            sidecar_job_id,
            timeout_code='switch_timeout',
            timeout_label='切号',
            result_base={'target': payload.target, 'accountId': payload.accountId},
        ),
        dedupe_key=SWITCH_DEDUPE_KEY,
        total=100,
        accounts=[payload.accountId],
        message='切号中',
    )
    if not created:  # 竞态：本地已有任务
        raise ApiError(409, 'switch_in_progress', '已有切换任务在执行，请等待其结束后重试')
    log.info('切号任务已创建 job=%s sidecarJob=%s target=%s', job_id, sidecar_job_id, payload.target)
    return JSONResponse(status_code=202, content={'jobId': job_id})


@router.get('/sessions')
async def list_sessions(
    client: SessionsClient = Query(...),
    accountId: str = Query(...),  # noqa: N803 - 契约字段名
    roots: str | None = Query(default=None, description='数据根覆盖，分号或逗号分隔（沙箱/非标准安装）'),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    params, _row = _session_params(runtime, client, accountId, roots)
    await runtime.sidecar_supervisor.ensure_ready()
    try:
        return await runtime.sidecar.sessions(params)
    except SidecarError as exc:
        _raise_sidecar(exc, runtime)


@router.get('/sessions/{client}/{session_id}')
async def session_detail(
    client: SessionsClient,
    session_id: str,
    accountId: str = Query(...),  # noqa: N803 - 契约字段名
    roots: str | None = Query(default=None),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    if not session_id.strip():
        raise ApiError(422, 'invalid_request', 'sessionId 不能为空')
    params, _row = _session_params(runtime, client, accountId, roots, include_client=False)
    await runtime.sidecar_supervisor.ensure_ready()
    try:
        return await runtime.sidecar.session_detail(client, session_id, params)
    except SidecarError as exc:
        _raise_sidecar(exc, runtime)


@router.post('/sessions/copy', response_model=JobAccepted)
async def copy_sessions(
    payload: SessionsCopyRequest,
    runtime: Runtime = Depends(get_runtime),
) -> JSONResponse:
    if not payload.sessionIds:
        raise ApiError(422, 'invalid_request', 'sessionIds 不能为空')
    from_row, from_secrets = _account_secrets(runtime, payload.fromAccountId)
    to_row, to_secrets = _account_secrets(runtime, payload.toAccountId)
    from_uid = _account_uid(from_secrets)
    to_uid = _account_uid(to_secrets)
    if not from_uid or not to_uid:
        raise ApiError(422, 'invalid_request', '账号凭据缺少 uid，无法定位客户端会话（请重新登录）')
    if from_row['id'] == to_row['id'] or from_uid == to_uid:
        raise ApiError(422, 'invalid_request', '源账号与目标账号不能相同')

    if runtime.jobs.active_for(SESSION_COPY_DEDUPE_KEY) is not None:
        raise ApiError(409, 'session_copy_in_progress', '已有会话复制任务在执行')

    body: dict[str, Any] = {
        'client': payload.client,
        'fromAccountId': from_row['id'],
        'toAccountId': to_row['id'],
        'sessionIds': list(payload.sessionIds),
        'options': {'restart': bool(payload.options.restart)},
        # sidecar 没有账号库：客户端侧身份只能靠 uid/variant 传下去
        'fromAccount': {
            'accountId': from_row['id'],
            'uid': from_uid,
            'variant': from_row['variant'],
        },
        'toAccount': {
            'accountId': to_row['id'],
            'uid': to_uid,
            'variant': to_row['variant'],
        },
    }
    if payload.roots:
        body['roots'] = list(payload.roots)

    await runtime.sidecar_supervisor.ensure_ready()
    try:
        sidecar_job_id = await runtime.sidecar.copy_sessions(body)
    except SidecarError as exc:
        _raise_sidecar(exc, runtime)

    job_id, created = runtime.jobs.submit(
        SESSION_COPY_JOB_TYPE,
        _sidecar_job_runner(
            runtime,
            sidecar_job_id,
            timeout_code='session_copy_timeout',
            timeout_label='会话复制',
            result_base={
                'client': payload.client,
                'fromAccountId': from_row['id'],
                'toAccountId': to_row['id'],
                'sessionIds': list(payload.sessionIds),
            },
        ),
        dedupe_key=SESSION_COPY_DEDUPE_KEY,
        total=100,
        accounts=[from_row['id'], to_row['id']],
        message='复制会话中',
    )
    if not created:
        raise ApiError(409, 'session_copy_in_progress', '已有会话复制任务在执行')
    log.info(
        '会话复制任务已创建 job=%s sidecarJob=%s client=%s sessions=%s',
        job_id,
        sidecar_job_id,
        payload.client,
        len(payload.sessionIds),
    )
    return JSONResponse(status_code=202, content={'jobId': job_id})
