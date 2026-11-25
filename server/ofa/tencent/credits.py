"""真实积分查询（billing get-user-resource）+ 60 秒缓存 + 失败保留旧值。

参考实现：`workbuddy-manager/server/services/tencent.py::fetch_credits`（MIT，只读参考）。
解析口径逐条对齐参考实现：
- 逐个套餐把负值钳 0 **再**累加；
- 有周期额度（`CycleCapacitySize>0`）时只看 Cycle 三字段，并把 remain 钳进 [0, size]，
  再用 `CycleCapacityUsed` 反修正一次；否则回退 `CapacityRemain`；
- 到期时间按 **UTC+8 墙钟**解析（腾讯给的是 +08:00 时间，与本机时区无关）。

缓存：同一账号 60 秒内重复查询直接命中，不重复打上游（参考实现同 TTL）。
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from ..config import Settings
from ..ids import iso_from_epoch, parse_iso
from ..security import dpapi
from . import realm
from .auth import AuthClient, UpstreamError, envelope

log = logging.getLogger(__name__)

_PACKAGE_END_LAYOUT = '%Y-%m-%d %H:%M:%S'
_PACKAGE_END_TZ = timezone(timedelta(hours=8))

# 套餐名称/状态字段（对齐 wb-switch `resource_summary`：PackageName 优先，
# 状态取原始 Status 数值）。
_PACKAGE_NAME_KEYS = ('PackageName', 'packageName')
_PACKAGE_STATUS_KEYS = ('Status', 'status')

FALLBACK_PACKAGE_LABEL = '积分包'
EXPIRING_SOON_DAYS = 7
MAX_PACKAGES = 100
_EXPIRING_SOON = timedelta(days=EXPIRING_SOON_DAYS)


@dataclass(frozen=True, slots=True)
class CreditPackage:
    """单个积分包（只保留 remaining>0 的包）。

    `expire_at` 是 ISO 8601 字符串（与 API 同形）；`status` 是上游 `Status`
    原值（数字），缺失时为 `unknown`。
    """

    remaining: int | float
    capacity: int | float
    expire_at: str | None
    label: str
    status: int | float | str


@dataclass(frozen=True, slots=True)
class CreditsResult:
    remaining: int | float | None
    capacity: int | float | None
    soonest_expire_at: str | None
    source: str = 'billing'
    packages: tuple[CreditPackage, ...] = ()


def _num(item: dict[str, Any], key: str) -> float:
    value = item.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def round_credits(value: float) -> int | float:
    """积分对外形态：整数去掉小数尾（1000.0 → 1000），否则保留两位。"""
    return int(value) if float(value).is_integer() else round(float(value), 2)


def package_remain(item: dict[str, Any]) -> float:
    size = _num(item, 'CycleCapacitySize')
    if size > 0:
        remain = min(max(_num(item, 'CycleCapacityRemain'), 0.0), size)
        used = size - remain
        cycle_used = _num(item, 'CycleCapacityUsed')
        if cycle_used > used:
            used = cycle_used
            if size >= used:
                remain = size - used
        return remain
    return _num(item, 'CapacityRemain')


def package_capacity(item: dict[str, Any]) -> float:
    size = _num(item, 'CycleCapacitySize')
    if size > 0:
        return size
    return max(0.0, _num(item, 'CapacitySize'))


def package_expiry(item: dict[str, Any]) -> int | None:
    """套餐到期时刻（epoch 秒）；字段缺失/解析失败返回 None（不拖垮整次查询）。"""
    raw = item.get('CycleEndTime')
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        naive = datetime.strptime(raw.strip(), _PACKAGE_END_LAYOUT)
    except ValueError:
        return None
    return int(naive.replace(tzinfo=_PACKAGE_END_TZ).timestamp())


def package_label(item: dict[str, Any]) -> str:
    """套餐展示名：取 `PackageName`，缺失/空白回退「积分包」。"""
    for key in _PACKAGE_NAME_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return FALLBACK_PACKAGE_LABEL


def package_status(item: dict[str, Any]) -> int | float | str:
    """上游 `Status` 原值：数字原样（整数值去掉小数尾），缺失返回 `unknown`。"""
    for key in _PACKAGE_STATUS_KEYS:
        if key not in item:
            continue
        value = item[key]
        if isinstance(value, bool) or value is None:
            return 'unknown'
        if isinstance(value, (int, float)):
            return round_credits(value)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return 'unknown'
            try:
                return round_credits(float(text))
            except ValueError:
                return text  # 非数字状态原样保留（前端自行决定展示）
        return 'unknown'
    return 'unknown'


def build_packages(accounts: Iterable[Any]) -> tuple[CreditPackage, ...]:
    """从 billing `Accounts` 数组构造积分包列表。

    - 只保留 remaining > 0；
    - 按 expireAt 升序，无到期时间的排最后（保持上游顺序，稳定排序）；
    - 最多 100 条（上游 PageSize=100，这里再钳一次防御脏数据）。
    """
    entries: list[tuple[int | None, int, CreditPackage]] = []
    for index, item in enumerate(accounts):
        if not isinstance(item, dict):
            continue
        remain = max(0.0, package_remain(item))
        if remain <= 0:
            continue
        expiry = package_expiry(item)
        entries.append(
            (
                expiry,
                index,
                CreditPackage(
                    remaining=round_credits(remain),
                    capacity=round_credits(package_capacity(item)),
                    expire_at=iso_from_epoch(expiry) if expiry is not None else None,
                    label=package_label(item),
                    status=package_status(item),
                ),
            )
        )
    # None（长期有效）排最后；同一时刻按上游顺序，便于对账。
    entries.sort(key=lambda entry: (entry[0] is None, entry[0] or 0, entry[1]))
    return tuple(package for _at, _index, package in entries[:MAX_PACKAGES])


def package_record(package: CreditPackage) -> dict[str, Any]:
    """入库形态（只含白名单字段，不含上游原始 item）。"""
    return {
        'remaining': package.remaining,
        'capacity': package.capacity,
        'expireAt': package.expire_at,
        'label': package.label,
        'status': package.status,
    }


def packages_json(packages: Iterable[CreditPackage]) -> str:
    return json.dumps([package_record(package) for package in packages], ensure_ascii=False)


def _stored_status(value: Any) -> int | float | str:
    if isinstance(value, bool) or value is None:
        return 'unknown'
    if isinstance(value, (int, float)):
        return round_credits(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return 'unknown'


def _public_package(record: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """公开形态：在入库字段基础上补 `used` / `expiringSoon` / `expired`。

    派生字段在**读取时**算，不是落库时算：一个明天到期的包，今天刷新、后天再看
    也应该显示「已过期」，不能停在刷新那一刻的判断。
    """
    remaining = record['remaining']
    capacity = record['capacity']
    try:
        used = round_credits(max(0.0, float(capacity) - float(remaining)))
    except (TypeError, ValueError):  # pragma: no cover - 入库前已校验为数字
        used = 0
    expire_at = record.get('expireAt')
    at = parse_iso(expire_at if isinstance(expire_at, str) else None)
    expired = at is not None and at <= now
    expiring_soon = at is not None and not expired and (at - now) <= _EXPIRING_SOON
    return {
        'remaining': remaining,
        'capacity': capacity,
        'expireAt': expire_at,
        'label': record['label'],
        'status': record['status'],
        'used': used,
        'expiringSoon': expiring_soon,
        'expired': expired,
    }


def packages_public(
    packages: Iterable[CreditPackage],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    moment = now or datetime.now().astimezone()
    return [_public_package(package_record(package), moment) for package in packages]


def decode_packages(
    raw: str | None,
    *,
    now: datetime | None = None,
    limit: int = MAX_PACKAGES,
) -> list[dict[str, Any]]:
    """`credits_packages_json` → API 字段；任何畸形数据都跳过，绝不抛异常。"""
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    moment = now or datetime.now().astimezone()
    result: list[dict[str, Any]] = []
    for item in items:
        if len(result) >= max(0, limit):
            break
        if not isinstance(item, dict):
            continue
        remaining = item.get('remaining')
        capacity = item.get('capacity')
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
            continue
        if isinstance(capacity, bool) or not isinstance(capacity, (int, float)):
            continue
        if float(remaining) <= 0:
            continue  # 与写入侧同一不变式：只展示仍有余额的包
        expire_at = item.get('expireAt')
        record = {
            'remaining': round_credits(float(remaining)),
            'capacity': round_credits(max(0.0, float(capacity))),
            'expireAt': expire_at.strip() if isinstance(expire_at, str) and expire_at.strip() else None,
            'label': str(item.get('label') or FALLBACK_PACKAGE_LABEL),
            'status': _stored_status(item.get('status')),
        }
        result.append(_public_package(record, moment))
    return result


def extract_resource_accounts(data: object) -> list | None:
    """不同层级信封包装下尽量取出套餐数组（对齐参考实现，最多下钻 4 层）。"""
    current = data
    for _ in range(4):
        if isinstance(current, dict):
            if isinstance(current.get('Accounts'), list):
                return current['Accounts']
            for key in ('Response', 'Data', 'data', 'response'):
                if isinstance(current.get(key), (dict, list)):
                    current = current[key]
                    break
            else:
                return None
        elif isinstance(current, list):
            return current
        else:
            return None
    return None


def resource_body(now: float | None = None) -> dict[str, Any]:
    stamp = time.time() if now is None else now
    return {
        'PageNumber': 1,
        'PageSize': 100,
        'ProductCode': 'p_tcaca',
        'Status': [0, 3],
        'PackageEndTimeRangeBegin': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(stamp)),
        'PackageEndTimeRangeEnd': time.strftime(
            '%Y-%m-%d %H:%M:%S', time.localtime(stamp + 365 * 101 * 24 * 3600)
        ),
    }


class CreditsClient:
    """调用 billing 接口查询实时积分。"""

    def __init__(self, settings: Settings, auth: AuthClient | None = None) -> None:
        self.settings = settings
        self._auth = auth

    @property
    def auth(self) -> AuthClient:
        if self._auth is None:
            self._auth = AuthClient(self.settings)
        return self._auth

    async def fetch(self, variant: str, secrets: dict[str, Any]) -> CreditsResult:
        access_token = str(secrets.get('access_token') or '')
        if not access_token:
            raise UpstreamError('upstream_error', '该账号无有效 accessToken')
        headers = realm.billing_headers(variant, secrets)
        body = resource_body()
        response: httpx.Response | None = None
        for path in realm.billing_paths(variant, 'user-resource'):
            response = await self.auth.request(
                'POST',
                f'{realm.billing_base(variant)}{path}',
                json=body,
                headers=headers,
            )
            if response.status_code != 404:
                break
        if response is None:  # pragma: no cover - billing_paths 永不为空
            raise UpstreamError('upstream_error', '没有可用的 billing 路径')
        code, data = envelope(response)
        if code != 0 or not data:
            raise UpstreamError('upstream_error', f'查询积分失败（code={code}）', status=response.status_code)
        accounts = extract_resource_accounts(data)
        if accounts is None:
            raise UpstreamError('upstream_error', '积分响应结构无法识别')

        total = 0.0
        capacity = 0.0
        expiries: list[int] = []
        for item in accounts:
            if not isinstance(item, dict):
                continue
            remain = max(0.0, package_remain(item))
            total += remain
            capacity += package_capacity(item)
            at = package_expiry(item) if remain > 0 else None
            if at is not None:
                expiries.append(at)
        expiries.sort()
        return CreditsResult(
            remaining=round_credits(total),
            capacity=round_credits(capacity),
            soonest_expire_at=iso_from_epoch(expiries[0]) if expiries else None,
            source='billing',
            packages=build_packages(accounts),
        )


class CreditsService:
    """积分服务：60 秒缓存 + 落库 + 失败保留旧值。"""

    def __init__(
        self,
        store: Any,
        settings: Settings,
        client: CreditsClient | None = None,
        ttl_provider: Callable[[], int] | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.client = client or CreditsClient(settings)
        self._cache: dict[str, tuple[float, CreditsResult]] = {}
        # 动态 TTL（GET/PUT /api/settings 的 credits.cacheTtlSec 热生效）
        self._ttl_provider = ttl_provider

    def ttl_sec(self) -> int:
        if self._ttl_provider is not None:
            try:
                return max(0, int(self._ttl_provider()))
            except Exception:  # noqa: BLE001 - 读取设置失败退回默认值
                pass
        return self.settings.credits_cache_ttl_sec

    # ── 缓存 ─────────────────────────────────────────────
    def cached(self, account_id: str) -> CreditsResult | None:
        entry = self._cache.get(account_id)
        if entry is None:
            return None
        stamp, result = entry
        if time.monotonic() - stamp > self.ttl_sec():
            return None
        return result

    def cache_age(self, account_id: str) -> int | None:
        entry = self._cache.get(account_id)
        return None if entry is None else max(0, int(time.monotonic() - entry[0]))

    def invalidate(self, account_id: str | None = None) -> None:
        if account_id is None:
            self._cache.clear()
        else:
            self._cache.pop(account_id, None)

    # ── 查询 ─────────────────────────────────────────────
    async def refresh(
        self,
        account_id: str,
        *,
        force: bool = False,
        reason: str = 'billing',
    ) -> dict[str, Any]:
        """查询一次积分并落库。返回任务结果片段（不含任何凭据）。

        `force=False` 时命中 60 秒缓存直接返回（`cached=True`），避免短时间内反复
        点刷新把请求全打到上游；`force=True` 绕过缓存。
        """
        row = self.store.get_row(account_id)
        if row is None:
            return {'accountId': account_id, 'ok': False, 'error': {'code': 'account_not_found', 'message': '账号不存在'}}
        variant = row['variant']
        if not force:
            cached = self.cached(account_id)
            if cached is not None:
                return {
                    'accountId': account_id,
                    'ok': True,
                    'remaining': cached.remaining,
                    'capacity': cached.capacity,
                    'soonestExpireAt': cached.soonest_expire_at,
                    'packages': packages_public(cached.packages),
                    'cached': True,
                    'cacheAgeSec': self.cache_age(account_id),
                    'error': None,
                }
        try:
            secrets = self.store.get_secrets(account_id) or {}
            result = await self.client.fetch(variant, secrets)
        except dpapi.NotSupported as exc:
            message = str(exc)
            self.store.save_credits_error(account_id, message)
            log.warning('积分查询不可用（平台不支持加密）account=%s', account_id)
            return {
                'accountId': account_id,
                'ok': False,
                'error': {'code': dpapi.NotSupported.code, 'message': message},
            }
        except dpapi.DpapiError as exc:
            message = f'凭据解密失败：{exc}'
            self.store.save_credits_error(account_id, message)
            return {'accountId': account_id, 'ok': False, 'error': {'code': 'dpapi_error', 'message': message}}
        except UpstreamError as exc:
            # 失败保留旧值，只写 credits_error（契约要求）
            self.store.save_credits_error(account_id, exc.message)
            log.info('积分查询失败 account=%s code=%s', account_id, exc.code)
            return {
                'accountId': account_id,
                'ok': False,
                'error': {'code': exc.code, 'message': exc.message},
            }
        except Exception as exc:  # noqa: BLE001 - 任何意外都要落成结构化错误，不能静默
            message = f'积分查询异常：{type(exc).__name__}'
            self.store.save_credits_error(account_id, message)
            log.warning('积分查询异常 account=%s err=%s', account_id, type(exc).__name__)
            return {
                'accountId': account_id,
                'ok': False,
                'error': {'code': 'upstream_error', 'message': message},
            }

        self.store.save_credits(
            account_id,
            remaining=result.remaining,
            capacity=result.capacity,
            soonest_expire_at=result.soonest_expire_at,
            source=result.source,
            reason=reason,
            packages=result.packages,
        )
        self._cache[account_id] = (time.monotonic(), result)
        log.info(
            '积分已更新 account=%s remaining=%s packages=%s',
            account_id,
            result.remaining,
            len(result.packages),
        )
        return {
            'accountId': account_id,
            'ok': True,
            'remaining': result.remaining,
            'capacity': result.capacity,
            'soonestExpireAt': result.soonest_expire_at,
            'packages': packages_public(result.packages),
            'cached': False,
            'error': None,
        }
