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

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ..models import (
    ClientLogoutRequest,
    ClientLogoutResponse,
    ClientTarget,
    ClientsResponse,
    JobAccepted,
    SingleClientResponse,
    SessionsClient,
    SessionsCopyRequest,
    SwitchRequest,
)
from ..runtime import Runtime
from ..security import dpapi
from ..sidecar.client import SidecarError
from ..sidecar.payload import account_uid, build_switch_payload
from ..sidecar.poll import (
    SidecarJobError as SidecarPollError,
    SidecarJobTimeout,
    poll_job,
)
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


def switch_payload(row: Any, secrets: dict[str, Any], request: SwitchRequest) -> dict[str, Any]:
    """构造 sidecar `POST /switch` 请求体（token 只在这里短暂出现）。"""
    try:
        return build_switch_payload(
            row,
            secrets,
            target=request.target,
            restart=request.options.restart,
            copy_sessions=request.options.copySessions,
        )
    except ValueError as exc:
        raise ApiError(422, 'invalid_request', str(exc)) from None


def session_params(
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
    uid = account_uid(secrets)
    if client in ('ide', 'vscode') and not uid:
        raise ApiError(
            422, 'invalid_request', f'{client} 会话需要 uid：账号凭据里没有 uid，请重新登录'
        )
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

    timeout_sec = float(runtime.settings.switch_timeout_sec)

    async def runner(handle) -> dict[str, Any]:  # noqa: ANN001 - JobHandle
        def on_progress(job: dict[str, Any]) -> None:
            total = job.get('total')
            progress = job.get('progress')
            handle.set_total(int(total) if isinstance(total, (int, float)) else 100)
            handle.set_progress(
                int(progress) if isinstance(progress, (int, float)) else 0,
                str(job.get('message') or ''),
            )

        try:
            job = await poll_job(
                runtime.sidecar,
                sidecar_job_id,
                timeout=timeout_sec,
                interval=float(runtime.settings.switch_poll_sec),
                on_progress=on_progress,
            )
        except SidecarJobTimeout as exc:
            raise SidecarJobError(timeout_code, f'{timeout_label}{exc.message}') from None
        except SidecarPollError as exc:
            raise SidecarJobError(exc.code, exc.message, exc.details) from None

        result = dict(result_base)
        result.update({'sidecarJobId': sidecar_job_id, 'sidecar': job})
        inner = job.get('result') if isinstance(job.get('result'), dict) else {}
        if 'linkSuggestion' in inner:
            # 暂存返回给前端；关联关系落库在下一片（session-links）
            result['linkSuggestion'] = inner['linkSuggestion']
        return result

    return runner


def enrich_link_suggestion(result: dict[str, Any]) -> None:
    """给 sidecar 的 linkSuggestion 补 `sourceSessionId`（契约要求，sidecar 目前不返回）。

    - 单会话复制：直接用请求里的源会话 id；
    - 批量复制：用 sidecar 逐条回执里的 `sourceId` 反查（按 `newId` 对应），
      并给每个 copy 附上 `sourceId`；只有全部 copy 同源时才写组级 `sourceSessionId`。
    """
    suggestion = result.get('linkSuggestion')
    if not isinstance(suggestion, dict):
        return
    sidecar_job = result.get('sidecar') if isinstance(result.get('sidecar'), dict) else {}
    sidecar_result = sidecar_job.get('result') if isinstance(sidecar_job.get('result'), dict) else {}
    sidecar_copies = sidecar_result.get('copies') if isinstance(sidecar_result.get('copies'), list) else []
    by_new_id = {
        str(item.get('newId')): str(item.get('sourceId'))
        for item in sidecar_copies
        if isinstance(item, dict) and item.get('newId') and item.get('sourceId')
    }

    copies = suggestion.get('copies') if isinstance(suggestion.get('copies'), list) else []
    source_ids: set[str] = set()
    for copy in copies:
        if not isinstance(copy, dict):
            continue
        source_id = str(copy.get('sourceId') or by_new_id.get(str(copy.get('sessionId') or '')) or '')
        if source_id:
            copy['sourceId'] = source_id
            source_ids.add(source_id)

    if suggestion.get('sourceSessionId'):
        return
    requested = result.get('sessionIds') if isinstance(result.get('sessionIds'), list) else []
    if len(requested) == 1:
        suggestion['sourceSessionId'] = requested[0]
    elif len(source_ids) == 1:
        suggestion['sourceSessionId'] = next(iter(source_ids))


def _map_client_accounts(runtime: Runtime, client: dict[str, Any]) -> dict[str, Any]:
    """把 sidecar 的 `accounts:[{variant,uidHash}]` 映射成 OFA accountId 列表。

    - `uidHash = sha256("{variant}:{uid}")` 小写 hex，用账号库的 `uid_hash` 直接对表；
    - 输出只含 `accountIds` 与 `accountId`（第一个匹配），**uidHash 不返回浏览器**；
    - 旧 sidecar 没有 `accounts` 字段时原样返回，不添加空字段。
    """
    entries = client.get('accounts')
    if not isinstance(entries, list):
        return client
    index = runtime.store.uid_index()
    account_ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        variant = str(entry.get('variant') or '')
        hashed = str(entry.get('uidHash') or '').lower()
        if not variant or not hashed:
            continue
        account_id = index.get((variant, hashed))
        if account_id and account_id not in account_ids:
            account_ids.append(account_id)
    mapped = {key: value for key, value in client.items() if key != 'accounts'}
    mapped['accountIds'] = account_ids
    mapped['accountId'] = account_ids[0] if account_ids else None
    return mapped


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
    mapped = [
        _map_client_accounts(runtime, client) if isinstance(client, dict) else client
        for client in clients
    ]
    return {
        'clients': mapped,
        'probedAt': payload.get('probedAt'),
        'sidecar': runtime.sidecar_status(),
    }


@router.get('/clients/{target}', response_model=SingleClientResponse)
async def get_client(
    target: ClientTarget,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """单端探测：原样透传 sidecar `GET /clients/{target}` 的 `client`。

    未知 target 由 `ClientTarget` 在本地拦截（422），不会请求 sidecar；
    401/400/不可达沿用 `_map_error` 的既有映射。
    """
    await runtime.sidecar_supervisor.ensure_ready()
    try:
        payload = await runtime.sidecar.client_info(target)
    except SidecarError as exc:
        _raise_sidecar(exc, runtime)
    client = payload.get('client')
    if not isinstance(client, dict):
        raise ApiError(502, 'sidecar_error', 'sidecar 返回的客户端信息格式异常')
    # 与 /clients 保持同一脱敏/映射口径：uidHash 不出后端，输出 accountIds。
    return {'client': _map_client_accounts(runtime, client)}


@router.post('/clients/logout', response_model=ClientLogoutResponse)
async def logout_client(
    payload: ClientLogoutRequest,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    """退出某个客户端的登录（只动客户端本地登录态，不碰 OFA 账号与凭据）。

    - sidecar 409 `client_running` 原样映射（前端提示先退出应用）；
    - 400 → 422 `invalid_request`，500 → 502（沿用 `SidecarError` 映射）；
    - sidecar 不可达按契约映射 502。
    """
    await runtime.sidecar_supervisor.ensure_ready()
    body = payload.model_dump(exclude_none=True)
    try:
        result = await runtime.sidecar.logout(body)
    except SidecarError as exc:
        if exc.code == 'sidecar_unavailable':
            # 本端点契约：上游不可达按 502 Bad Gateway 返回
            _raise_sidecar(
                SidecarError('sidecar_unavailable', exc.message, status=502), runtime
            )
        _raise_sidecar(exc, runtime)
    runtime.store.audit(
        'client.logout',
        detail={'target': payload.target, 'variant': payload.variant},
    )
    return result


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
    params, _row = session_params(runtime, client, accountId, roots)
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
    params, _row = session_params(runtime, client, accountId, roots, include_client=False)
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
    from_uid = account_uid(from_secrets)
    to_uid = account_uid(to_secrets)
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

    base_runner = _sidecar_job_runner(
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
    )

    async def runner_with_links(handle) -> dict[str, Any]:  # noqa: ANN001 - JobHandle
        result = await base_runner(handle)
        enrich_link_suggestion(result)
        try:
            links = runtime.session_links.ensure_from_copy_result(result)
            if links:
                result['links'] = links
        except Exception:  # noqa: BLE001 - 自动建组失败不能影响复制任务
            log.warning('复制后自动建会话关联失败（已忽略）', exc_info=True)
        return result

    job_id, created = runtime.jobs.submit(
        SESSION_COPY_JOB_TYPE,
        runner_with_links,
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
