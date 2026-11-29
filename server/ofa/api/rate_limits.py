"""`GET /api/rate-limits`：模型限额台账（网关留痕 + 本机客户端日志扫描）。

口径（重要，先读这段再改动）：

- **网关来源**：`AccountPool.penalize(kind=soft_rate, model=...)`，即 `/v1/*` 转发时
  上游回 429 / 软限流才入账。只记经本网关转发的请求。
- **日志来源**：`ofa.accounts.log_limits` 只读扫描 `~/.codebuddy/logs`，把 CodeBuddy CLI
  直连上游撞到的 `quota_token_limit` / 429 补进同一份台账。扫描带 30 秒缓存，15 秒轮询
  不会反复读文件；不写任何文件，不打印 uid/token。
- **合并规则**：按 `(accountId, model)` 去重，**网关优先**（同样的键以网关条目的
  `resetAt` 为准；日志只补网关没观察到的模型）。
- **`source`**：只有网关条目时 `gateway`；日志扫描返回条目时 `gateway+logs`。
- **不持久化**：两边都只在内存里，进程重启即清。
- **无事件返回空数组**：不返回 404，也不编造占位条目。

响应形状（docs/API_CONTRACT.md §4「模型限额」）::

    {
      "scannedAt": "2026-11-25T22:00:00+08:00",
      "source": "gateway+logs",
      "accounts": [
        {"accountId": "acc_01H...", "limited": [
          {"model": "deepseek-v4.1-flash", "resetAt": 0,
           "firstSeenAt": 1789999900000, "hitCount": 3}
        ]}
      ]
    }

- `resetAt` / `firstSeenAt` 是 **epoch 毫秒**（与前端 `Date.now()` 同刻度，省掉客户端解析）；
  `resetAt=0` 表示客户端日志里没有官方重置时刻（未知，不是「立即重置」）。
- `scannedAt` 按契约用 ISO 8601 带时区。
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

#: 数据来源标记：只有网关 / 网关 + 客户端日志。
SOURCE_GATEWAY = 'gateway'
SOURCE_GATEWAY_LOGS = 'gateway+logs'

router = APIRouter(tags=['rate-limits'], dependencies=[Depends(require_admin)])


@router.get('/rate-limits')
def rate_limits(runtime: Runtime = Depends(get_runtime)) -> dict[str, Any]:
    """当前仍生效的模型限额快照（网关内存台账 + 30s 缓存的日志扫描，不写库）。"""
    gateway_rows = runtime.gateway.pool.rate_limits()
    log_rows = runtime.log_limits.scan()
    return {
        'scannedAt': now_iso(),
        'source': SOURCE_GATEWAY_LOGS if log_rows else SOURCE_GATEWAY,
        'accounts': merge_limits(gateway_rows, log_rows),
    }


def merge_limits(
    gateway_rows: list[dict[str, Any]], log_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """按 `(accountId, model)` 合并；先写的网关条目优先，后写的日志只补空缺。"""
    merged: dict[str, dict[str, dict[str, Any]]] = {}
    for rows in (gateway_rows, log_rows):
        for row in rows:
            account_id = str(row['accountId'])
            bucket = merged.setdefault(account_id, {})
            for entry in row['limited']:
                bucket.setdefault(entry['model'], dict(entry))
    accounts = [
        {
            'accountId': account_id,
            'limited': sorted(bucket.values(), key=lambda item: (item['resetAt'], item['model'])),
        }
        for account_id, bucket in merged.items()
        if bucket
    ]
    accounts.sort(key=lambda row: row['accountId'])
    return accounts


__all__ = ['router', 'merge_limits']
