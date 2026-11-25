"""网关管理面（M3）：密钥 CRUD、请求日志、统计、模型目录、测试台。

本模块刻意独立：`main.py` / `runtime.py` / `gateway/*` 由其它片持有，这里只新增文件，
由集成方在 `create_app()` 里挂一行：

    from .api import gateway_admin
    gateway_admin.install(app)                 # 等价于 include_router(prefix='/api', guarded)

自己挂也可以：

    app.include_router(gateway_admin.router, prefix='/api', dependencies=[Depends(require_admin)])

约定（docs/API_CONTRACT.md §4 / docs/DB_SCHEMA.md 的 api_keys / request_logs / usage_*）：

- **密钥明文只出现一次**：创建与轮换的响应里给 `secret`，此后任何接口都只回
  `id / prefix / name / 限额 / 用量`，绝不回 hash（`key_hash` 连字段名都不出现在响应里）。
  `PATCH /api/keys/{id}` 只改限额/白名单/名称/停用（不接收明文或 hash），
  `GET /api/keys/{id}/usage` 给单密钥的每日台账、最近 IP 与 top 模型。
- **日志只读**：`request_logs` 里没有请求/响应正文列，接口也不做任何拼接；错误码/模型/IP
  这些可诊断字段照原样给出，但不含 token、hash、prompt。
- **所有列表查询有 limit 上限**（见 `*_MAX` 常量）；日志分页用主键 keyset（`id < cursor`），
  不用 OFFSET，避免深翻页越翻越慢。
- **统计**只从 `usage_daily` / `usage_hourly` / `request_logs` 聚合，不猜数；没有数据就返回 0
  或 `null`，不编造倍率（模型目录的 `multiplier` 恒为 `null`，另给实测
  `observedCreditsPerRequest`）。
- **测试台**（`POST /api/playground/chat`）不建密钥，直接复用网关的
  `chat.chat_completions`（同一套选号/换号/流式透传/401 刷新），只是把密钥上下文换成
  管理员上下文；访问控制由 `require_admin` 负责，本模块不做额外鉴权。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import secrets
from datetime import date, datetime, timedelta
from typing import Any, Callable, Sequence

from fastapi import APIRouter, Body, Depends, FastAPI, Query, Request

from ..gateway import upstream as gateway_upstream
from ..gateway.auth import ApiKeyContext, hash_key
from ..gateway.chat import chat_completions
from ..gateway.models import ACCOUNT_LEVEL_KINDS, STATIC_MODELS
from ..gateway.pool import NoAccountAvailable
from ..ids import new_id, now_iso, parse_iso
from ..runtime import Runtime
from .deps import client_host, get_runtime, require_admin
from .errors import ApiError

log = logging.getLogger(__name__)

# ── 常量（上限在这里收口，端点里不再出现魔法数字）─────────
KEY_PREFIX = 'sk-ofa-'
KEY_RANDOM_BYTES = 20  # → 40 位十六进制，约 160 bit 熵
PREFIX_LEN = 8  # 与 docs/DB_SCHEMA.md 的 `prefix`（前 8 位，用于展示）一致
NAME_MAX = 64
IP_LIST_MAX = 100
IP_LIST_ITEM_MAX = 64
MODEL_LIST_MAX = 200
MODEL_ID_MAX = 128
MAX_IPS_MAX = 1000
TOKEN_QUOTA_MAX = 1_000_000_000

KEYS_LIMIT_MAX = 200
LOGS_LIMIT_MAX = 200
DAILY_DAYS_MAX = 90
HOURLY_HOURS_MAX = 168
LATENCY_SAMPLE_MAX = 5000
USAGE_MODEL_MAX = 50
USAGE_KEY_MAX = 100
IP_COUNT_KEY_MAX = 5000
KEY_ROW_MAX = 5000

PROTOCOLS = ('chat', 'responses', 'messages')
VARIANTS = ('cn', 'ai')

#: PATCH /api/keys/{id} 可写的字段（其余一律 422，明文/hash 字段显式拒绝）。
KEY_UPDATE_FIELDS = frozenset(
    {
        'name',
        'expiresAt',
        'maxIps',
        'ipAllowlist',
        'modelAllowlist',
        'tokenQuota',
        'variantLimit',
        'disabled',
    }
)
#: 密钥材料：绝不接受写入，也不做「静默忽略」（便于前端尽早发现拼错字段）。
KEY_SECRET_FIELDS = frozenset({'secret', 'key', 'key_hash', 'keyHash', 'hash'})
#: 只读展示字段：前端把 GET 的 KeyView 整个回传时忽略，不报错。
#: `prefix` 只是展示用的 8 位前缀，不参与鉴权，所以归到这一组。
KEY_DISPLAY_FIELDS = frozenset(
    {'id', 'prefix', 'tokensUsed', 'ipCount', 'remainingQuota', 'createdAt', 'lastUsedAt'}
)
IPS_LIST_MAX = 100
TOP_MODELS_MAX = 10

#: 模型目录里声明给前端的固定能力：本网关确定支持的下限（上游不给能力矩阵）。
BASE_CAPABILITIES = ('chat', 'stream')

_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})
_FALSY = frozenset({'', '0', 'false', 'no', 'off'})


# ── 小工具 ───────────────────────────────────────────────
def _invalid(field: str, message: str, value: Any = None) -> ApiError:
    """422 `invalid_request`：details 里给字段级线索，值一律截断。"""
    details: dict[str, Any] = {'field': field, 'message': message}
    if value is not None:
        details['value'] = str(value)[:64]
    return ApiError(422, 'invalid_request', f'{field} 非法：{message}', details)


def _as_bool(raw: str | None, field: str) -> bool:
    text = (raw or '').strip().lower()
    if text in _TRUTHY:
        return True
    if text in _FALSY:
        return False
    raise _invalid(field, '只接受 true/false/1/0', text)


def _json_list(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    text = str(raw).strip()
    if not text:
        return []
    try:
        value = json.loads(text)
    except ValueError:
        return []
    return list(value) if isinstance(value, list) else []


def _dumps_or_none(values: Sequence[str]) -> str | None:
    return json.dumps(list(values), ensure_ascii=False) if values else None


def _percentiles(values: Sequence[int]) -> dict[str, Any]:
    """P50/P95（最近样本，见 `LATENCY_SAMPLE_MAX`）。空样本给 null 而不是 0。"""
    data = sorted(int(item) for item in values)
    if not data:
        return {'count': 0, 'p50': None, 'p95': None, 'max': None}

    def pick(ratio: float) -> int:
        index = min(len(data) - 1, max(0, int(round(ratio * (len(data) - 1)))))
        return data[index]

    return {'count': len(data), 'p50': pick(0.5), 'p95': pick(0.95), 'max': data[-1]}


def _today() -> date:
    return datetime.now().astimezone().date()


def _day_start_iso(day: date) -> str:
    """当天 00:00 的 ISO 串（与 `ids.now_iso()` 同格式，可直接做字符串比较）。"""
    return datetime.combine(day, datetime.min.time()).astimezone().isoformat(timespec='seconds')


# ── 入参校验（写接口用；读接口用 FastAPI Query 约束）──────
def _clean_name(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid('name', '必填，1..%d 个字符' % NAME_MAX)
    name = raw.strip()
    if len(name) > NAME_MAX:
        raise _invalid('name', '最长 %d 个字符' % NAME_MAX, len(name))
    return name


def _clean_variant(raw: Any) -> str | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str) or raw.strip().lower() not in VARIANTS:
        raise _invalid('variantLimit', "只能是 'cn' / 'ai' / null", raw)
    return raw.strip().lower()


def _clean_expires(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid('expiresAt', '必须是 ISO 8601 字符串或 null', raw)
    text = raw.strip()
    moment = parse_iso(text)
    if moment is None:
        raise _invalid('expiresAt', '无法解析为 ISO 8601', text)
    if moment <= datetime.now().astimezone():
        raise _invalid('expiresAt', '必须是未来时刻', text)
    return moment.isoformat(timespec='seconds')


def _optional_int(raw: Any, field: str, *, minimum: int, maximum: int) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _invalid(field, '必须是整数或 null', raw)
    if raw < minimum or raw > maximum:
        raise _invalid(field, '必须在 %d..%d 之间' % (minimum, maximum), raw)
    return int(raw)


def _as_list(raw: Any, field: str, *, max_items: int) -> list[Any]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise _invalid(field, '必须是数组', type(raw).__name__)
    if len(raw) > max_items:
        raise _invalid(field, '最多 %d 项' % max_items, len(raw))
    return raw


def _clean_ip_list(raw: Any) -> list[str]:
    """IP / CIDR 白名单：逐项校验并归一化（`10.0.0.5/24` → `10.0.0.0/24`）。"""
    entries = _as_list(raw, 'ipAllowlist', max_items=IP_LIST_MAX)
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            raise _invalid('ipAllowlist', '每项必须是非空字符串', entry)
        text = entry.strip()
        if len(text) > IP_LIST_ITEM_MAX:
            raise _invalid('ipAllowlist', '单项最长 %d 个字符' % IP_LIST_ITEM_MAX, text[:32])
        try:
            normalized = (
                str(ipaddress.ip_network(text, strict=False))
                if '/' in text
                else str(ipaddress.ip_address(text))
            )
        except ValueError:
            raise _invalid('ipAllowlist', '不是合法的 IP 或 CIDR 网段', text) from None
        if normalized not in seen:
            seen.add(normalized)
            cleaned.append(normalized)
    return cleaned


def _clean_disabled(raw: Any) -> bool:
    """`disabled` 只接受 JSON 布尔（0/1 也拒），避免前端传字符串把停用当成启用。"""
    if isinstance(raw, bool):
        return raw
    raise _invalid('disabled', '必须是布尔值 true/false', raw)


def _clean_model_list(raw: Any) -> list[str]:
    entries = _as_list(raw, 'modelAllowlist', max_items=MODEL_LIST_MAX)
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            raise _invalid('modelAllowlist', '每项必须是非空字符串', entry)
        model_id = entry.strip()
        if len(model_id) > MODEL_ID_MAX:
            raise _invalid('modelAllowlist', '单项最长 %d 个字符' % MODEL_ID_MAX, model_id[:32])
        if model_id not in seen:
            seen.add(model_id)
            cleaned.append(model_id)
    return cleaned


# ── 密钥视图 ─────────────────────────────────────────────
def _key_view(row: Any, ip_count: int = 0) -> dict[str, Any]:
    """对外密钥视图：只有前缀、限额与用量，没有 `key_hash`，也没有明文。"""
    quota = row['token_quota']
    quota_int = int(quota) if quota is not None else None
    used = int(row['tokens_used'] or 0)
    return {
        'id': str(row['id']),
        'name': str(row['name'] or ''),
        'prefix': str(row['prefix'] or ''),
        'variantLimit': str(row['variant_limit']) if row['variant_limit'] else None,
        'expiresAt': row['expires_at'],
        'maxIps': int(row['max_ips']) if row['max_ips'] is not None else None,
        'ipAllowlist': [str(item) for item in _json_list(row['ip_allowlist_json'])],
        'modelAllowlist': [str(item) for item in _json_list(row['model_allowlist_json'])],
        'tokenQuota': quota_int,
        'tokensUsed': used,
        'remainingQuota': max(0, quota_int - used) if quota_int and quota_int > 0 else None,
        'disabled': bool(int(row['disabled'] or 0)),
        'ipCount': int(ip_count),
        'createdAt': str(row['created_at']),
        'lastUsedAt': row['last_used_at'],
    }


def _key_row(runtime: Runtime, key_id: str) -> Any:
    row = runtime.db.query_one('SELECT * FROM api_keys WHERE id = ?', (key_id,))
    if row is None:
        raise ApiError(404, 'key_not_found', '密钥不存在')
    return row


def _new_secret() -> str:
    """`sk-ofa-<40 位十六进制>`。只在创建/轮换的响应里出现一次。"""
    return f'{KEY_PREFIX}{secrets.token_hex(KEY_RANDOM_BYTES)}'


# ── 密钥：读 / 建 / 删 / 轮换 ─────────────────────────────
def _list_keys(runtime: Runtime, limit: int) -> dict[str, Any]:
    rows = runtime.db.query(
        'SELECT * FROM api_keys ORDER BY created_at DESC, id DESC LIMIT ?', (int(limit),)
    )
    counts = {
        str(row['key_id']): int(row['ip_count'] or 0)
        for row in runtime.db.query(
            'SELECT key_id, COUNT(*) AS ip_count FROM api_key_ips GROUP BY key_id LIMIT ?',
            (IP_COUNT_KEY_MAX,),
        )
    }
    return {
        'keys': [_key_view(row, counts.get(str(row['id']), 0)) for row in rows],
        'snapshotAt': now_iso(),
    }


def _create_key(runtime: Runtime, payload: dict[str, Any], *, ip: str) -> dict[str, Any]:
    name = _clean_name(payload.get('name'))
    variant = _clean_variant(payload.get('variantLimit'))
    expires_at = _clean_expires(payload.get('expiresAt'))
    max_ips = _optional_int(payload.get('maxIps'), 'maxIps', minimum=1, maximum=MAX_IPS_MAX)
    ip_allowlist = _clean_ip_list(payload.get('ipAllowlist'))
    model_allowlist = _clean_model_list(payload.get('modelAllowlist'))
    token_quota = _optional_int(
        payload.get('tokenQuota'), 'tokenQuota', minimum=1, maximum=TOKEN_QUOTA_MAX
    )

    secret = _new_secret()
    key_id = new_id('key')
    stamp = now_iso()
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO api_keys (id, name, key_hash, prefix, variant_limit, expires_at, max_ips,'
            ' ip_allowlist_json, model_allowlist_json, token_quota, tokens_used, disabled, created_at)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)',
            (
                key_id,
                name,
                hash_key(secret),
                secret[:PREFIX_LEN],
                variant,
                expires_at,
                max_ips,
                _dumps_or_none(ip_allowlist),
                _dumps_or_none(model_allowlist),
                token_quota,
                stamp,
            ),
        )
    runtime.store.audit(
        'key.create',
        target=key_id,
        detail={'name': name, 'prefix': secret[:PREFIX_LEN]},
        ip=ip or None,
    )
    log.info('密钥已创建 id=%s name=%s prefix=%s', key_id, name, secret[:PREFIX_LEN])
    row = _key_row(runtime, key_id)
    return {'key': _key_view(row), 'secret': secret}


def _update_key(runtime: Runtime, key_id: str, payload: dict[str, Any], *, ip: str) -> dict[str, Any]:
    """PATCH：只改传入的字段（`null`/`[]` = 清空），其余保持原值。

    安全：明文/hash 字段**显式拒绝且不回显其值**（错误体里只出现字段名）；
    `disabled=true` 后网关下一次请求即 401（`ApiKeyService.authenticate` 每次查库）。
    """
    _key_row(runtime, key_id)  # 不存在就先 404
    for field in payload:
        if field in KEY_SECRET_FIELDS:
            raise ApiError(
                422,
                'invalid_request',
                f'不接受密钥材料字段：{field}',
                {'field': field, 'message': '换新明文请用 POST /api/keys/{id}/rotate'},
            )
        if field in KEY_DISPLAY_FIELDS:
            continue  # 前端把 GET 的 KeyView 整个回传时忽略只读字段
        if field not in KEY_UPDATE_FIELDS:
            raise _invalid(field, '不可写字段（可写：%s）' % '/'.join(sorted(KEY_UPDATE_FIELDS)))

    assignments: list[str] = []
    params: list[Any] = []
    changed: list[str] = []

    def assign(column: str, value: Any, label: str) -> None:
        assignments.append(f'{column} = ?')
        params.append(value)
        changed.append(label)

    if 'name' in payload:
        assign('name', _clean_name(payload['name']), 'name')
    if 'variantLimit' in payload:
        assign('variant_limit', _clean_variant(payload['variantLimit']), 'variantLimit')
    if 'expiresAt' in payload:
        assign('expires_at', _clean_expires(payload['expiresAt']), 'expiresAt')
    if 'maxIps' in payload:
        assign(
            'max_ips',
            _optional_int(payload['maxIps'], 'maxIps', minimum=1, maximum=MAX_IPS_MAX),
            'maxIps',
        )
    if 'ipAllowlist' in payload:
        assign(
            'ip_allowlist_json',
            _dumps_or_none(_clean_ip_list(payload['ipAllowlist'])),
            'ipAllowlist',
        )
    if 'modelAllowlist' in payload:
        assign(
            'model_allowlist_json',
            _dumps_or_none(_clean_model_list(payload['modelAllowlist'])),
            'modelAllowlist',
        )
    if 'tokenQuota' in payload:
        assign(
            'token_quota',
            _optional_int(
                payload['tokenQuota'], 'tokenQuota', minimum=1, maximum=TOKEN_QUOTA_MAX
            ),
            'tokenQuota',
        )
    if 'disabled' in payload:
        assign('disabled', 1 if _clean_disabled(payload['disabled']) else 0, 'disabled')

    if not changed:
        raise ApiError(
            422,
            'invalid_request',
            'PATCH 至少要包含一个可写字段',
            {'fields': sorted(KEY_UPDATE_FIELDS)},
        )

    params.append(key_id)
    with runtime.db.write() as conn:
        conn.execute(f'UPDATE api_keys SET {", ".join(assignments)} WHERE id = ?', tuple(params))
    runtime.store.audit('key.update', target=key_id, detail={'fields': changed}, ip=ip or None)
    log.info('密钥已更新 id=%s fields=%s', key_id, ','.join(changed))
    count = runtime.db.scalar('SELECT COUNT(*) FROM api_key_ips WHERE key_id = ?', (key_id,))
    return _key_view(_key_row(runtime, key_id), int(count or 0))


def _rotate_key(runtime: Runtime, key_id: str, *, ip: str) -> dict[str, Any]:
    row = _key_row(runtime, key_id)
    secret = _new_secret()
    with runtime.db.write() as conn:
        conn.execute(
            'UPDATE api_keys SET key_hash = ?, prefix = ? WHERE id = ?',
            (hash_key(secret), secret[:PREFIX_LEN], key_id),
        )
    runtime.store.audit(
        'key.rotate',
        target=key_id,
        detail={'name': str(row['name'] or ''), 'prefix': secret[:PREFIX_LEN]},
        ip=ip or None,
    )
    log.info('密钥已轮换 id=%s 旧明文立即失效', key_id)
    return {'key': _key_view(_key_row(runtime, key_id)), 'secret': secret}


def _delete_key(runtime: Runtime, key_id: str, *, ip: str) -> dict[str, Any]:
    row = _key_row(runtime, key_id)
    with runtime.db.write() as conn:
        # 显式删 IP 记录（不依赖 PRAGMA foreign_keys 一定开着），再删主行。
        conn.execute('DELETE FROM api_key_ips WHERE key_id = ?', (key_id,))
        conn.execute('DELETE FROM api_keys WHERE id = ?', (key_id,))
    runtime.store.audit(
        'key.delete',
        target=key_id,
        detail={'name': str(row['name'] or ''), 'prefix': str(row['prefix'] or '')},
        ip=ip or None,
    )
    log.info('密钥已删除 id=%s', key_id)
    return {'deleted': True, 'id': key_id}


def _key_usage(runtime: Runtime, key_id: str, days: int) -> dict[str, Any]:
    """单密钥用量：窗口内每日（补零）+ 窗口总量 + 全量总量 + 最近 IP + top 模型。

    数据只来自 `usage_daily` 与 `api_key_ips`：没有请求/响应正文，也没有 hash/明文。
    `topModels` 与 `lifetime` 用全量口径（密钥详情页要回答「这把 key 长期在用什么模型」），
    `share` 的分母是 `lifetime.requests`。
    """
    row = _key_row(runtime, key_id)
    today = _today()
    wanted = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    first, last = wanted[0].isoformat(), wanted[-1].isoformat()

    rows = runtime.db.query(
        'SELECT day, COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits'
        ' FROM usage_daily WHERE key_id = ? AND day >= ? AND day <= ? GROUP BY day',
        (key_id, first, last),
    )
    known = {str(item['day']): item for item in rows}
    daily: list[dict[str, Any]] = []
    totals = {'requests': 0, 'tokensIn': 0, 'tokensOut': 0, 'credits': 0}
    for moment in wanted:
        day = moment.isoformat()
        bucket = known.get(day)
        requests = int(bucket['requests'] or 0) if bucket is not None else 0
        tokens_in = int(bucket['tokens_in'] or 0) if bucket is not None else 0
        tokens_out = int(bucket['tokens_out'] or 0) if bucket is not None else 0
        credits = int(bucket['credits'] or 0) if bucket is not None else 0
        daily.append(
            {
                'day': day,
                'requests': requests,
                'tokensIn': tokens_in,
                'tokensOut': tokens_out,
                'tokens': tokens_in + tokens_out,
                'credits': credits,
            }
        )
        totals['requests'] += requests
        totals['tokensIn'] += tokens_in
        totals['tokensOut'] += tokens_out
        totals['credits'] += credits
    totals['tokens'] = totals['tokensIn'] + totals['tokensOut']

    life = runtime.db.query_one(
        'SELECT COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits FROM usage_daily WHERE key_id = ?',
        (key_id,),
    )
    lifetime = {
        'requests': int(life['requests'] or 0),
        'tokensIn': int(life['tokens_in'] or 0),
        'tokensOut': int(life['tokens_out'] or 0),
        'credits': int(life['credits'] or 0),
    }
    lifetime['tokens'] = lifetime['tokensIn'] + lifetime['tokensOut']

    ip_rows = runtime.db.query(
        'SELECT ip, first_seen, last_seen FROM api_key_ips WHERE key_id = ?'
        ' ORDER BY last_seen DESC, ip ASC LIMIT ?',
        (key_id, IPS_LIST_MAX),
    )
    ips = [
        {'ip': str(item['ip']), 'firstSeen': item['first_seen'], 'lastSeen': item['last_seen']}
        for item in ip_rows
    ]

    model_rows = runtime.db.query(
        'SELECT model, COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits'
        " FROM usage_daily WHERE key_id = ? AND model != '' GROUP BY model"
        ' ORDER BY requests DESC, model ASC LIMIT ?',
        (key_id, TOP_MODELS_MAX),
    )
    denominator = lifetime['requests']
    top_models = []
    for item in model_rows:
        requests = int(item['requests'] or 0)
        tokens_in = int(item['tokens_in'] or 0)
        tokens_out = int(item['tokens_out'] or 0)
        top_models.append(
            {
                'model': str(item['model']),
                'requests': requests,
                'tokensIn': tokens_in,
                'tokensOut': tokens_out,
                'tokens': tokens_in + tokens_out,
                'credits': int(item['credits'] or 0),
                'share': round(requests / denominator, 4) if denominator else 0.0,
            }
        )

    ip_count = runtime.db.scalar('SELECT COUNT(*) FROM api_key_ips WHERE key_id = ?', (key_id,))
    return {
        'key': _key_view(row, int(ip_count or 0)),
        'days': days,
        'from': first,
        'to': last,
        'totals': totals,
        'lifetime': lifetime,
        'daily': daily,
        'ips': ips,
        'topModels': top_models,
    }


# ── 日志 ────────────────────────────────────────────────
def _status_clause(raw: str) -> tuple[str, tuple[Any, ...]]:
    """`status=404` → 精确匹配；`status=4xx` → 区间；空 → 不过滤。"""
    text = (raw or '').strip().lower()
    if not text:
        return '', ()
    if text.isdigit():
        return ' AND l.status_code = ?', (int(text),)
    if len(text) == 3 and text[0] in '12345' and text[1:] == 'xx':
        base = int(text[0]) * 100
        return ' AND l.status_code BETWEEN ? AND ?', (base, base + 99)
    raise _invalid('status', "只接受三位状态码或 '2xx'/'4xx'/'5xx'", text)


def _log_view(row: Any) -> dict[str, Any]:
    """只读视图：不含请求/响应正文，也不含任何凭据（表里本来也没有）。"""
    cache_hit = row['cache_hit']
    return {
        'id': int(row['id']),
        'ts': row['ts'],
        'keyId': row['key_id'],
        'keyName': row['key_name'],
        'keyPrefix': row['key_prefix'],
        'accountId': row['account_id'],
        'protocol': row['protocol'],
        'model': row['model'],
        'statusCode': row['status_code'],
        'firstTokenMs': row['first_token_ms'],
        'totalMs': row['total_ms'],
        'promptTokens': row['prompt_tokens'],
        'completionTokens': row['completion_tokens'],
        'credit': row['credit'],
        'cacheHit': None if cache_hit is None else bool(int(cache_hit)),
        'clientIp': row['client_ip'],
        'errorCode': row['error_code'],
    }


def _list_logs(
    runtime: Runtime,
    *,
    limit: int,
    cursor: str,
    key_id: str,
    model: str,
    status: str,
    protocol: str,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if cursor.strip():
        try:
            before = int(cursor.strip())
        except ValueError:
            raise _invalid('cursor', '分页游标非法', cursor) from None
        clauses.append(' AND l.id < ?')
        params.append(before)
    if key_id.strip():
        clauses.append(' AND l.key_id = ?')
        params.append(key_id.strip())
    if model.strip():
        clauses.append(' AND l.model = ?')
        params.append(model.strip())
    if protocol.strip():
        chosen = protocol.strip().lower()
        if chosen not in PROTOCOLS:
            raise _invalid('protocol', "只接受 'chat'/'responses'/'messages'", chosen)
        clauses.append(' AND l.protocol = ?')
        params.append(chosen)
    status_sql, status_params = _status_clause(status)
    clauses.append(status_sql)
    params.extend(status_params)

    sql = (
        'SELECT l.*, k.name AS key_name, k.prefix AS key_prefix'
        ' FROM request_logs l LEFT JOIN api_keys k ON k.id = l.key_id'
        ' WHERE 1 = 1' + ''.join(clauses) + ' ORDER BY l.id DESC LIMIT ?'
    )
    params.append(int(limit))
    rows = runtime.db.query(sql, tuple(params))
    logs = [_log_view(row) for row in rows]
    next_cursor = str(logs[-1]['id']) if len(logs) >= int(limit) and logs else None
    return {'logs': logs, 'nextCursor': next_cursor}


# ── 统计 ────────────────────────────────────────────────
def _usage_totals(
    runtime: Runtime, *, day: str = '', since_day: str = '', until_day: str = ''
) -> dict[str, int]:
    """`usage_daily` 求和：给 `day` 时是单日，给 `since_day`/`until_day` 时是区间。"""
    sql = (
        'SELECT COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits FROM usage_daily'
    )
    params: tuple[Any, ...] = ()
    if day:
        sql += ' WHERE day = ?'
        params = (day,)
    elif since_day:
        sql += ' WHERE day >= ? AND day <= ?'
        params = (since_day, until_day or _today().isoformat())
    row = runtime.db.query_one(sql, params)
    return {
        'requests': int(row['requests'] or 0),
        'tokensIn': int(row['tokens_in'] or 0),
        'tokensOut': int(row['tokens_out'] or 0),
        'credits': int(row['credits'] or 0),
    }


def _request_totals(runtime: Runtime, since_iso: str) -> dict[str, Any]:
    row = runtime.db.query_one(
        'SELECT COUNT(*) AS total,'
        ' COALESCE(SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END), 0) AS errors'
        ' FROM request_logs WHERE ts >= ?',
        (since_iso,),
    )
    total = int(row['total'] or 0)
    errors = int(row['errors'] or 0)
    return {'logRequests': total, 'errors': errors, 'errorRate': round(errors / total, 4) if total else 0.0}


def _latency(runtime: Runtime, since_iso: str) -> dict[str, Any]:
    rows = runtime.db.query(
        'SELECT first_token_ms FROM request_logs WHERE ts >= ? AND first_token_ms IS NOT NULL'
        ' ORDER BY id DESC LIMIT ?',
        (since_iso, LATENCY_SAMPLE_MAX),
    )
    return _percentiles([int(row['first_token_ms']) for row in rows])


def _window(runtime: Runtime, *, since_day: str, until_day: str, since_iso: str) -> dict[str, Any]:
    usage = (
        _usage_totals(runtime, day=until_day)
        if since_day == until_day
        else _usage_totals(runtime, since_day=since_day, until_day=until_day)
    )
    bucket = _request_totals(runtime, since_iso)
    return {
        'requests': usage['requests'],
        'tokensIn': usage['tokensIn'],
        'tokensOut': usage['tokensOut'],
        'tokens': usage['tokensIn'] + usage['tokensOut'],
        'credits': usage['credits'],
        **bucket,
        'firstTokenMs': _latency(runtime, since_iso),
    }


def _overview(runtime: Runtime) -> dict[str, Any]:
    today = _today()
    week_start = today - timedelta(days=6)
    return {
        'today': _window(
            runtime,
            since_day=today.isoformat(),
            until_day=today.isoformat(),
            since_iso=_day_start_iso(today),
        ),
        'last7Days': _window(
            runtime,
            since_day=week_start.isoformat(),
            until_day=today.isoformat(),
            since_iso=_day_start_iso(week_start),
        ),
        'generatedAt': now_iso(),
    }


def _daily(runtime: Runtime, days: int) -> dict[str, Any]:
    today = _today()
    wanted = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    first, last = wanted[0].isoformat(), wanted[-1].isoformat()
    rows = runtime.db.query(
        'SELECT day, COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits'
        ' FROM usage_daily WHERE day >= ? AND day <= ? GROUP BY day',
        (first, last),
    )
    known = {str(row['day']): row for row in rows}
    out: list[dict[str, Any]] = []
    for moment in wanted:
        key = moment.isoformat()
        row = known.get(key)
        tokens_in = int(row['tokens_in'] or 0) if row is not None else 0
        tokens_out = int(row['tokens_out'] or 0) if row is not None else 0
        out.append(
            {
                'day': key,
                'requests': int(row['requests'] or 0) if row is not None else 0,
                'tokensIn': tokens_in,
                'tokensOut': tokens_out,
                'tokens': tokens_in + tokens_out,
                'credits': int(row['credits'] or 0) if row is not None else 0,
            }
        )
    return {'days': out, 'from': first, 'to': last}


def _hourly(runtime: Runtime, hours: int) -> dict[str, Any]:
    now = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
    wanted = [now - timedelta(hours=offset) for offset in range(hours - 1, -1, -1)]
    keys = [moment.strftime('%Y-%m-%dT%H') for moment in wanted]
    rows = runtime.db.query(
        'SELECT hour, COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits'
        ' FROM usage_hourly WHERE hour >= ? AND hour <= ? GROUP BY hour',
        (keys[0], keys[-1]),
    )
    known = {str(row['hour']): row for row in rows}
    out: list[dict[str, Any]] = []
    for key in keys:
        row = known.get(key)
        tokens_in = int(row['tokens_in'] or 0) if row is not None else 0
        tokens_out = int(row['tokens_out'] or 0) if row is not None else 0
        out.append(
            {
                'hour': key,
                'requests': int(row['requests'] or 0) if row is not None else 0,
                'tokensIn': tokens_in,
                'tokensOut': tokens_out,
                'tokens': tokens_in + tokens_out,
                'credits': int(row['credits'] or 0) if row is not None else 0,
            }
        )
    return {'hours': out, 'from': keys[0], 'to': keys[-1]}


def _model_stats(runtime: Runtime) -> dict[str, Any]:
    rows = runtime.db.query(
        'SELECT model, COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits'
        " FROM usage_daily WHERE model != '' GROUP BY model"
        ' ORDER BY requests DESC, model ASC LIMIT ?',
        (USAGE_MODEL_MAX,),
    )
    total = sum(int(row['requests'] or 0) for row in rows)
    models = []
    for row in rows:
        requests = int(row['requests'] or 0)
        tokens_in = int(row['tokens_in'] or 0)
        tokens_out = int(row['tokens_out'] or 0)
        models.append(
            {
                'model': str(row['model']),
                'requests': requests,
                'tokensIn': tokens_in,
                'tokensOut': tokens_out,
                'tokens': tokens_in + tokens_out,
                'credits': int(row['credits'] or 0),
                'share': round(requests / total, 4) if total else 0.0,
            }
        )
    return {'models': models, 'generatedAt': now_iso()}


def _key_stats(runtime: Runtime) -> dict[str, Any]:
    rows = runtime.db.query(
        'SELECT key_id, COALESCE(SUM(requests), 0) AS requests,'
        ' COALESCE(SUM(tokens_in), 0) AS tokens_in,'
        ' COALESCE(SUM(tokens_out), 0) AS tokens_out,'
        ' COALESCE(SUM(credits), 0) AS credits'
        ' FROM usage_daily GROUP BY key_id ORDER BY requests DESC LIMIT ?',
        (USAGE_KEY_MAX,),
    )
    keys = {
        str(row['id']): row
        for row in runtime.db.query('SELECT * FROM api_keys LIMIT ?', (KEY_ROW_MAX,))
    }
    out: list[dict[str, Any]] = []
    for row in rows:
        key_id = str(row['key_id'] or '')
        known = keys.get(key_id)
        tokens_in = int(row['tokens_in'] or 0)
        tokens_out = int(row['tokens_out'] or 0)
        quota = known['token_quota'] if known is not None else None
        quota_int = int(quota) if quota is not None else None
        out.append(
            {
                'keyId': key_id or None,
                'name': str(known['name']) if known is not None else None,
                'prefix': str(known['prefix']) if known is not None else None,
                'requests': int(row['requests'] or 0),
                'tokensIn': tokens_in,
                'tokensOut': tokens_out,
                'tokens': tokens_in + tokens_out,
                'credits': int(row['credits'] or 0),
                'tokenQuota': quota_int,
                'tokensUsed': int(known['tokens_used'] or 0) if known is not None else 0,
                'remainingQuota': (
                    max(0, quota_int - int(known['tokens_used'] or 0))
                    if known is not None and quota_int and quota_int > 0
                    else None
                ),
            }
        )
    return {'keys': out, 'generatedAt': now_iso()}


# ── 模型目录 ─────────────────────────────────────────────
async def _probe_variant(runtime: Runtime, variant: str) -> list[dict[str, Any]]:
    """用一个可用账号探一次上游目录；失败返回空列表（调用方回退静态清单）。

    与 `gateway/models.py` 的探测同口径：只有账号级错误才罚号，端点/网络问题不罚。
    """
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
        entries: list[dict[str, Any]] = []
        for item in models:
            model_id = str(item.get('id') or '').strip()
            if not model_id:
                continue
            entries.append(
                {
                    'id': model_id,
                    'displayName': str(item.get('name') or model_id),
                    'contextWindow': item.get('contextWindow'),
                    'maxOutput': item.get('maxOutputTokens'),
                    'source': 'upstream',
                }
            )
        return entries


def _static_catalog() -> list[dict[str, Any]]:
    return [
        {
            'id': model_id,
            'displayName': model_id,
            'contextWindow': context,
            'maxOutput': max_output,
            'source': 'static',
        }
        for model_id, context, max_output in STATIC_MODELS
    ]


def _observed_credits(runtime: Runtime) -> dict[str, float]:
    """实测「每次请求消耗积分」：来自 usage_daily，不是倍率配置（上游没给）。"""
    rows = runtime.db.query(
        "SELECT model, COALESCE(SUM(credits), 0) AS credits, COALESCE(SUM(requests), 0) AS requests"
        " FROM usage_daily WHERE model != '' GROUP BY model LIMIT ?",
        (USAGE_MODEL_MAX,),
    )
    out: dict[str, float] = {}
    for row in rows:
        requests = int(row['requests'] or 0)
        if requests > 0:
            out[str(row['model'])] = round(int(row['credits'] or 0) / requests, 4)
    return out


async def _catalog(runtime: Runtime, *, refresh: bool) -> tuple[list[dict[str, Any]], str]:
    cache = runtime.gateway.models_cache
    if refresh:
        cache.clear()
    ttl = runtime.settings.gateway_models_ttl_sec
    collected: dict[str, dict[str, Any]] = {}
    served_cache = 0
    refreshed = 0
    for variant in VARIANTS:
        entries = cache.get(variant, ttl)
        if entries is None:
            entries = await _probe_variant(runtime, variant)
            if entries:
                cache.put(variant, entries)
                refreshed += 1
        else:
            served_cache += 1
        for item in entries or ():
            collected.setdefault(str(item['id']), item)

    if not collected:
        return _static_catalog(), 'static'
    source = 'upstream' if refreshed else ('cache' if served_cache else 'upstream')
    return list(collected.values()), source


def _catalog_item(entry: dict[str, Any], observed: dict[str, float]) -> dict[str, Any]:
    model_id = str(entry['id'])
    return {
        'id': model_id,
        'displayName': str(entry.get('displayName') or model_id),
        'contextWindow': entry.get('contextWindow'),
        'maxOutput': entry.get('maxOutput'),
        # 上游不提供积分倍率，这里恒为 null（不编造）；实测值另给 observedCreditsPerRequest。
        'multiplier': None,
        'capabilities': list(BASE_CAPABILITIES),
        'source': str(entry.get('source') or 'upstream'),
        'observedCreditsPerRequest': observed.get(model_id),
    }


# ── 路由器装配 ───────────────────────────────────────────
def _build(runtime_dep: Callable[..., Runtime]) -> APIRouter:
    """按运行时依赖构造路由。`runtime_dep` 可以是 `get_runtime` 或绑定了实例的闭包。"""
    api = APIRouter(tags=['gateway-admin'])

    # ── 密钥 CRUD ───────────────────────────────────────
    @api.get('/keys')
    def list_keys(
        limit: int = Query(default=50, ge=1, le=KEYS_LIMIT_MAX),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _list_keys(runtime, limit)

    @api.get('/keys/{key_id}')
    def get_key(key_id: str, runtime: Runtime = Depends(runtime_dep)) -> dict[str, Any]:
        row = _key_row(runtime, key_id)
        count = runtime.db.scalar(
            'SELECT COUNT(*) FROM api_key_ips WHERE key_id = ?', (key_id,)
        )
        return _key_view(row, int(count or 0))

    @api.get('/keys/{key_id}/usage')
    def key_usage(
        key_id: str,
        days: int = Query(default=30, ge=1, le=DAILY_DAYS_MAX),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _key_usage(runtime, key_id, days)

    @api.post('/keys', status_code=201)
    def create_key(
        request: Request,
        payload: dict[str, Any] = Body(default_factory=dict),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _create_key(runtime, payload, ip=client_host(request))

    @api.patch('/keys/{key_id}')
    def patch_key(
        key_id: str,
        request: Request,
        payload: dict[str, Any] = Body(default_factory=dict),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _update_key(runtime, key_id, payload, ip=client_host(request))

    @api.delete('/keys/{key_id}')
    def delete_key(key_id: str, request: Request, runtime: Runtime = Depends(runtime_dep)) -> dict[str, Any]:
        return _delete_key(runtime, key_id, ip=client_host(request))

    @api.post('/keys/{key_id}/rotate')
    def rotate_key(key_id: str, request: Request, runtime: Runtime = Depends(runtime_dep)) -> dict[str, Any]:
        return _rotate_key(runtime, key_id, ip=client_host(request))

    # ── 日志 ────────────────────────────────────────────
    @api.get('/logs')
    def list_logs(
        limit: int = Query(default=50, ge=1, le=LOGS_LIMIT_MAX),
        cursor: str = Query(default=''),
        keyId: str = Query(default=''),  # noqa: N803 - 契约字段名
        model: str = Query(default=''),
        status: str = Query(default=''),
        protocol: str = Query(default=''),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _list_logs(
            runtime,
            limit=limit,
            cursor=cursor,
            key_id=keyId,
            model=model,
            status=status,
            protocol=protocol,
        )

    # ── 统计 ────────────────────────────────────────────
    @api.get('/stats/overview')
    def stats_overview(runtime: Runtime = Depends(runtime_dep)) -> dict[str, Any]:
        return _overview(runtime)

    @api.get('/stats/daily')
    def stats_daily(
        days: int = Query(default=14, ge=1, le=DAILY_DAYS_MAX),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _daily(runtime, days)

    @api.get('/stats/hourly')
    def stats_hourly(
        hours: int = Query(default=24, ge=1, le=HOURLY_HOURS_MAX),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        return _hourly(runtime, hours)

    @api.get('/stats/models')
    def stats_models(runtime: Runtime = Depends(runtime_dep)) -> dict[str, Any]:
        return _model_stats(runtime)

    @api.get('/stats/keys')
    def stats_keys(runtime: Runtime = Depends(runtime_dep)) -> dict[str, Any]:
        return _key_stats(runtime)

    # ── 模型目录 ────────────────────────────────────────
    @api.get('/models')
    async def list_models(
        refresh: str = Query(default=''),
        runtime: Runtime = Depends(runtime_dep),
    ) -> dict[str, Any]:
        force = _as_bool(refresh, 'refresh')
        entries, source = await _catalog(runtime, refresh=force)
        observed = _observed_credits(runtime)
        return {
            'models': [_catalog_item(entry, observed) for entry in entries],
            'fetchedAt': now_iso(),
            'source': source,
        }

    # ── 测试台 ──────────────────────────────────────────
    @api.post('/playground/chat')
    async def playground_chat(
        request: Request,
        runtime: Runtime = Depends(runtime_dep),
    ) -> Any:
        """管理员测试台：直接复用 `/v1/chat/completions` 的实现，不建密钥、不扣配额。

        请求/响应与 OpenAI Chat Completions 完全一致（含 `stream=true` 的真透传）；
        选号、换号、401 刷新、埋点都走同一套 `GatewayService`。
        """
        admin = ApiKeyContext(
            key_id='admin',
            name='playground',
            is_admin=True,
            client_ip=client_host(request),
        )
        log.info('测试台请求 ip=%s', admin.client_ip or '-')
        return await chat_completions(request, runtime, admin)

    return api


#: 模块级路由：依赖 `app.state.runtime`（与其它 `/api` 模块一致）。
router = _build(get_runtime)


def build_router(runtime: Runtime) -> APIRouter:
    """把管理面路由绑定到一个具体 Runtime（临时 app / 嵌入式挂载用）。"""

    def _bound() -> Runtime:
        return runtime

    return _build(_bound)


def install(app: FastAPI, runtime: Runtime | None = None) -> APIRouter:
    """一行接入：`/api` 前缀 + `require_admin` 守卫。

    传 `runtime` 时路由绑定该实例（`app.state.runtime` 仍需就绪，因为鉴权依赖它）；
    不传时沿用模块级 `router`，由 `app.state.runtime` 提供运行时。
    """
    api_router = router if runtime is None else build_router(runtime)
    app.include_router(api_router, prefix='/api', dependencies=[Depends(require_admin)])
    return api_router


__all__ = ['router', 'build_router', 'install']
