"""扫码登录端点。

契约里没有单独的 poll 路径——`GET /api/auth/login/{flowId}` 本身就是轮询端点，
每次调用向腾讯查询一次（前端按 `pollIntervalMs` 节流；CLI 同理）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from ..accounts.login import LoginConflict
from ..models import LoginFlowResponse, LoginStartRequest, LoginStartResponse
from ..runtime import Runtime
from ..tencent.auth import UpstreamError
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/auth', tags=['auth'])


def upstream_api_error(exc: UpstreamError) -> ApiError:
    status = 504 if exc.code == 'upstream_timeout' else 502
    return ApiError(status, exc.code, exc.message)


@router.post('/login/start', response_model=LoginStartResponse, response_model_exclude_none=True)
async def start_login(
    payload: LoginStartRequest,
    response: Response,
    runtime: Runtime = Depends(get_runtime),
) -> dict:
    try:
        body, created = await runtime.login.start(payload.variant, payload.includeAuthUrl)
    except UpstreamError as exc:
        raise upstream_api_error(exc) from None
    response.status_code = 201 if created else 200
    return body


@router.get('/login/{flow_id}', response_model=LoginFlowResponse)
async def poll_login(flow_id: str, runtime: Runtime = Depends(get_runtime)) -> dict:
    try:
        body = await runtime.login.poll(flow_id)
    except UpstreamError as exc:  # 兜底：正常情况下 poll 内部已把上游错误写进 flow.error
        raise upstream_api_error(exc) from None
    if body is None:
        raise ApiError(404, 'flow_not_found', '登录流程不存在')
    return body


@router.post('/login/{flow_id}/cancel', response_model=LoginFlowResponse)
def cancel_login(flow_id: str, runtime: Runtime = Depends(get_runtime)) -> dict:
    try:
        body = runtime.login.cancel(flow_id)
    except LoginConflict as exc:
        raise ApiError(exc.http_status, exc.code, str(exc)) from None
    if body is None:
        raise ApiError(404, 'flow_not_found', '登录流程不存在')
    return body
