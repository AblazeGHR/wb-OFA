"""会话关联 API：建组 / 列表 / 删除 / 同步。

- 建组幂等：同 `(client, sourceAccountId, sourceSessionId)` 只更新标题与副本；
- 删除只删关联行，**不删会话**；
- 同步是**同步返回**（sidecar `/sessions/sync` 返回 200 判定载荷），多副本串行、
  单个副本超时 60s（`OFA_SESSION_SYNC_TIMEOUT` 可调），单副本失败继续其余。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ..accounts.session_links import SessionLinkError
from ..models import (
    DeleteSessionLinkResponse,
    SessionLink,
    SessionLinkCreateRequest,
    SessionLinksResponse,
    SessionLinkSyncRequest,
    SessionLinkSyncResponse,
)
from ..runtime import Runtime
from .deps import get_runtime
from .errors import ApiError

router = APIRouter(prefix='/session-links', tags=['session-links'])


def _raise_link_error(exc: SessionLinkError) -> None:
    raise ApiError(exc.http_status, exc.code, exc.message, exc.details) from None


@router.get('', response_model=SessionLinksResponse)
def list_links(
    client: str | None = Query(default=None),
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    return {'links': runtime.session_links.list(client)}


@router.post('', response_model=SessionLink)
def create_link(
    payload: SessionLinkCreateRequest,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    try:
        return runtime.session_links.create(payload.model_dump())
    except SessionLinkError as exc:
        _raise_link_error(exc)
        raise  # pragma: no cover


@router.delete('/{link_id}', response_model=DeleteSessionLinkResponse)
def delete_link(link_id: str, runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    if not runtime.session_links.delete(link_id):
        raise ApiError(404, 'link_not_found', '会话关联不存在')
    return {'deleted': True, 'id': link_id}


@router.post('/{link_id}/sync', response_model=SessionLinkSyncResponse)
async def sync_link(
    link_id: str,
    payload: SessionLinkSyncRequest,
    runtime: Runtime = Depends(get_runtime),
) -> dict[str, Any]:
    await runtime.sidecar_supervisor.ensure_ready()
    try:
        return await runtime.session_links.sync(
            link_id,
            overwrite=payload.overwrite,
            target_account_id=payload.targetAccountId,
        )
    except SessionLinkError as exc:
        _raise_link_error(exc)
        raise  # pragma: no cover
