"""GET /api/health —— 存活与版本。M1 无 sidecar，固定 `down`。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from ..models import Health
from ..runtime import Runtime
from .deps import get_runtime

router = APIRouter(tags=['system'])


@router.get('/health', response_model=Health)
def health(runtime: Runtime = Depends(get_runtime)) -> dict:
    return {
        'ok': True,
        'version': runtime.settings.version,
        'uptimeSec': runtime.uptime_sec(),
        'sidecar': runtime.sidecar_status(),
    }
