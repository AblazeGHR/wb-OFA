"""`GET /api/rate-limits`：模型限额台账（只看本网关自己观察到的 429 / 软限流）。

口径（重要，先读这段再改动）：

- **只覆盖经 OFA 网关的请求**：数据来自 `AccountPool.penalize(kind=soft_rate, model=...)`，
  即 `/v1/*` 转发时上游回 429 / 软限流才入账。
- **不扫客户端日志**：不读 `~/.wb-switch`、不读 CodeBuddy CLI/IDE 的会话或日志，也不做任何
  文件扫描。所以本地 CLI/IDE 直连上游产生的限额**不在这份台账里**（后续可接 sidecar 补齐）。
- **不持久化**：台账与池内冷却一样只在内存里，进程重启即清。
- **无事件返回空数组**：不返回 404，也不编造占位条目。

响应形状（docs/API_CONTRACT.md §4「模型限额」）::

    {
      "scannedAt": "2026-11-25T22:00:00+08:00",
      "source": "gateway",
      "accounts": [
        {"accountId": "acc_01H...", "limited": [
          {"model": "glm-5.2", "resetAt": 1790000000000,
           "firstSeenAt": 1789999900000, "hitCount": 3}
        ]}
      ]
    }

- `resetAt` / `firstSeenAt` 是 **epoch 毫秒**（与前端 `Date.now()` 同刻度，省掉客户端解析）；
  `scannedAt` 按契约用 ISO 8601 带时区。
- `accounts` 只含当前仍有受限模型的账号；账号按 `accountId` 升序，账号内按 `resetAt` 升序。
- 响应里没有任何凭据、uid 或 prompt/正文。

鉴权：`require_admin`（设置了 `OFA_ADMIN_TOKEN` 要 Bearer，否则仅接受 loopback），
与其它管理端接口同一套；本模块自带这条依赖，挂载方不必重复声明。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..ids import now_iso
from ..runtime import Runtime
from .deps import get_runtime, require_admin

#: 数据来源标记：只有网关自己的内存台账这一种，先固定写死，将来接 sidecar 时再扩。
SOURCE_GATEWAY = 'gateway'

router = APIRouter(tags=['rate-limits'], dependencies=[Depends(require_admin)])


@router.get('/rate-limits')
def rate_limits(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    """当前仍生效的模型限额快照（纯内存读取：无外部请求、无文件扫描、不写库）。"""
    return {
        'scannedAt': now_iso(),
        'source': SOURCE_GATEWAY,
        'accounts': runtime.gateway.pool.rate_limits(),
    }


__all__ = ['router']
