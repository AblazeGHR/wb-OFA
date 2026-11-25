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

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from ..config import Settings
from ..ids import iso_from_epoch
from ..security import dpapi
from . import realm
from .auth import AuthClient, UpstreamError, envelope

log = logging.getLogger(__name__)

_PACKAGE_END_LAYOUT = '%Y-%m-%d %H:%M:%S'
_PACKAGE_END_TZ = timezone(timedelta(hours=8))


@dataclass(frozen=True, slots=True)
class CreditsResult:
    remaining: int | float | None
    capacity: int | float | None
    soonest_expire_at: str | None
    source: str = 'billing'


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
        )
        self._cache[account_id] = (time.monotonic(), result)
        log.info('积分已更新 account=%s remaining=%s', account_id, result.remaining)
        return {
            'accountId': account_id,
            'ok': True,
            'remaining': result.remaining,
            'capacity': result.capacity,
            'soonestExpireAt': result.soonest_expire_at,
            'cached': False,
            'error': None,
        }
