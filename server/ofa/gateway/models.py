"""`GET /v1/models`：优先上游模型目录，失败回退静态清单并标注 `source`。

上游目录按 variant 走不同端点（国内企业端点 `/console/enterprises/personal/models`，
国际 `/v2/enterprises/personal/models`，两者都再补一路 `/v3/config`），见
`gateway.upstream.MODELS_PATHS`。探测结果按 variant 缓存
`gateway_models_ttl_sec` 秒，避免客户端反复拉列表把上游打爆。

回退清单是**种子清单**（来源：参考实现 workbuddy2api 的 `context_catalog.go`
实测/公开模型表），只保证形状正确、id 可用；真实可用性以上游探测为准。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..api.deps import get_runtime
from ..runtime import Runtime
from . import upstream as gateway_upstream
from .auth import ApiKeyContext, require_api_key
from .pool import NoAccountAvailable
from .service import ModelsCache

log = logging.getLogger(__name__)

router = APIRouter(tags=['gateway'])

OWNER = 'workbuddy'

#: 回退种子清单（id, 上下文窗口, 最大输出）。上游探测失败时使用。
#: 数值取自参考实现 workbuddy2api 的 `context_catalog.go`（实测 + models.dev 共识）；
#: `auto` 是上游的自动选模型别名，能力未知所以不填数字。
STATIC_MODELS: tuple[tuple[str, int | None, int | None], ...] = (
    ('auto', None, None),
    ('glm-5.2', 1_000_000, 131_072),
    ('glm-5.3', 1_000_000, 131_072),
    ('glm-5.3-flash', 1_000_000, 131_072),
    ('glm-5.1', 200_000, 131_072),
    ('kimi-k3', 1_048_576, 131_072),
    ('kimi-k2.7', 256_000, 65_536),
    ('kimi-k2.6', 256_000, 262_144),
    ('kimi-k2.5', 164_000, 262_144),
    ('deepseek-v4-pro', 1_000_000, 384_000),
    ('deepseek-v4-flash', 1_000_000, 384_000),
    ('minimax-m3', 512_000, 512_000),
    ('hy3', 192_000, 64_000),
    ('gpt-5.5', 1_050_000, 128_000),
    ('gpt-5.4', 1_050_000, 128_000),
    ('gemini-3.5-flash', 1_048_576, 65_536),
)


def _entry(
    model_id: str,
    source: str,
    *,
    name: str = '',
    context: int | None = None,
    max_output: int | None = None,
    target: str = '',
) -> dict[str, Any]:
    item: dict[str, Any] = {
        'id': model_id,
        'object': 'model',
        'created': 0,
        'owned_by': OWNER,
        'source': source,
    }
    if name and name != model_id:
        item['name'] = name
    if context:
        item['context_window'] = int(context)
    if max_output:
        item['max_output_tokens'] = int(max_output)
    if target:
        # 别名条目：`target` 是它解析到的真实模型（客户端不需要猜）。
        item['target'] = target
    return item


def static_models() -> list[dict[str, Any]]:
    return [
        _entry(model_id, 'static', context=context, max_output=max_output)
        for model_id, context, max_output in STATIC_MODELS
    ]


def _resolve_variants(key: ApiKeyContext) -> tuple[str, ...]:
    if key.variant_limit:
        return (key.variant_limit,)
    return ('cn', 'ai')


#: 探测模型目录时**只对这些分类**罚账号：它们反映账号本身有问题。
#: `not_found` / `server` / 超时是端点或网络层面的，罚号会误伤接下来的聊天请求
#: （例如上游没有企业模型端点时，一个 404 就把好号冷却 30 秒）。
ACCOUNT_LEVEL_KINDS = frozenset(
    {
        gateway_upstream.KIND_SOFT_RATE,
        gateway_upstream.KIND_HARD_CREDIT,
        gateway_upstream.KIND_SESSION_DEAD,
        gateway_upstream.KIND_ACCOUNT_FAULT,
        gateway_upstream.KIND_UNAUTHORIZED,
        gateway_upstream.KIND_WAF_BLOCK,
    }
)


@router.get('/models')
async def list_models(
    runtime: Runtime = Depends(get_runtime),
    key: ApiKeyContext = Depends(require_api_key),
) -> JSONResponse:
    cache: ModelsCache = runtime.gateway.models_cache
    ttl = runtime.settings.gateway_models_ttl_sec

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for variant in _resolve_variants(key):
        cached = cache.get(variant, ttl)
        if cached is None:
            cached = await _probe_variant(runtime, variant)
            if cached:
                cache.put(variant, cached)
        for item in cached or ():
            if item['id'] in seen:
                continue
            seen.add(item['id'])
            collected.append(item)

    source = 'upstream' if collected else 'static'
    if not collected:
        collected = static_models()
    if key.model_allowlist is not None:
        collected = [item for item in collected if item['id'] in key.model_allowlist]
    collected = _append_aliases(collected, runtime.gateway.prefs.model_aliases(), key)
    return JSONResponse(
        {'object': 'list', 'data': collected, 'source': source},
        headers={'Cache-Control': 'no-store'},
    )


def _append_aliases(
    models: list[dict[str, Any]], aliases: dict[str, str], key: ApiKeyContext
) -> list[dict[str, Any]]:
    """把别名作为额外模型条目追加到列表末尾（`source="alias"` + `target`）。

    - **真实模型优先**：别名与真实模型同 id 时不追加（客户端看到的是真模型）；
    - 白名单：别名或它的真实模型任一被允许就展示（与请求侧放行口径一致）。
    """
    if not aliases:
        return models
    existing = {str(item.get('id') or '') for item in models}
    out = list(models)
    for alias in sorted(aliases):
        target = aliases[alias]
        if not alias or alias in existing:
            continue
        if key.model_allowlist is not None and alias not in key.model_allowlist and target not in key.model_allowlist:
            continue
        out.append(_entry(alias, 'alias', target=target))
        existing.add(alias)
    return out


async def _probe_variant(runtime: Runtime, variant: str) -> list[dict[str, Any]]:
    """用一个可用账号探一次上游模型目录；失败返回空列表（由调用方回退静态清单）。"""
    tried: set[str] = set()
    while True:
        try:
            selection = runtime.gateway.pool.acquire(variant=variant, exclude=tried)
        except NoAccountAvailable:
            return []
        tried.add(selection.account_id)
        try:
            secrets = runtime.store.get_secrets(selection.account_id) or {}
        except Exception as exc:  # noqa: BLE001 - 凭据坏就换号
            runtime.gateway.pool.release(selection.account_id, ok=False)
            log.info('模型目录探测跳过账号 account=%s err=%s', selection.account_id, type(exc).__name__)
            continue
        models: list[dict[str, Any]] | None = None
        try:
            models = await runtime.gateway.upstream.fetch_models(
                variant=selection.variant, secrets=secrets
            )
        except gateway_upstream.UpstreamFailure as failure:
            models = None
            if failure.kind in ACCOUNT_LEVEL_KINDS:
                runtime.gateway.pool.penalize(
                    selection.account_id, failure.kind, reason=failure.message, model=''
                )
            log.info(
                '模型目录探测失败 variant=%s account=%s kind=%s',
                variant,
                selection.account_id,
                failure.kind,
            )
        finally:
            runtime.gateway.pool.release(selection.account_id, ok=models is not None)
        if models is None:
            continue
        entries = [
            _entry(
                item['id'],
                'upstream',
                name=str(item.get('name') or ''),
                context=item.get('contextWindow'),
                max_output=item.get('maxOutputTokens'),
            )
            for item in models
            if item.get('id')
        ]
        if entries:
            log.info('模型目录已更新 variant=%s count=%s', variant, len(entries))
            return entries
        return []


__all__ = ['router', 'static_models']
