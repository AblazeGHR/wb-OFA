"""网关装配：密钥服务 + 账号池 + 上游客户端 + 埋点。

`Runtime.create()` 只调 `GatewayService.create()`，其余模块（`chat`/`models`）通过
`request.app.state.runtime.gateway` 拿到这些单例，避免每个请求 new 客户端导致
连接池与池状态打架。

埋点是**内存里的滚动样本**：本片不建 `request_logs` 表（日志/统计是后续片），但
首字延迟/总耗时必须有地方看——`snapshot()` 供后续统计接口与排障直接复用。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx

from ..config import Settings
from ..db import Database
from . import auth as gateway_auth
from . import logstore as gateway_logstore
from . import pool as gateway_pool
from . import retention as gateway_retention
from . import settings_store as gateway_settings
from . import upstream as gateway_upstream

log = logging.getLogger(__name__)


@dataclass
class GatewayMetrics:
    """网关滚动埋点：请求数、错误数、首字/总耗时样本、错误分类计数。"""

    sample_size: int = 200
    requests: int = 0
    errors: int = 0
    streams: int = 0
    first_token_ms: deque[int] = field(default_factory=lambda: deque(maxlen=200))
    total_ms: deque[int] = field(default_factory=lambda: deque(maxlen=200))
    error_kinds: Counter = field(default_factory=Counter)
    #: 协议降级/丢弃类计数（如 thinking 丢弃）：不进错误统计，但要可观测。
    notes: Counter = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(
        self,
        *,
        status_code: int,
        first_token_ms: int | None,
        total_ms: int | None,
        stream: bool,
        error_kind: str = '',
    ) -> None:
        with self._lock:
            self.requests += 1
            if stream:
                self.streams += 1
            if status_code >= 400:
                self.errors += 1
                if error_kind:
                    self.error_kinds[error_kind] += 1
            if first_token_ms is not None and first_token_ms >= 0:
                self.first_token_ms.append(int(first_token_ms))
            if total_ms is not None and total_ms >= 0:
                self.total_ms.append(int(total_ms))

    def note(self, name: str) -> None:
        """记一次「能力缺失导致的降级/丢弃」，供排障与后续统计读。"""
        with self._lock:
            self.notes[name] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            first = list(self.first_token_ms)
            total = list(self.total_ms)
            return {
                'requests': self.requests,
                'errors': self.errors,
                'streams': self.streams,
                'firstTokenMs': _percentiles(first),
                'totalMs': _percentiles(total),
                'errorKinds': dict(self.error_kinds),
                'notes': dict(self.notes),
            }

    def reset(self) -> None:
        with self._lock:
            self.requests = 0
            self.errors = 0
            self.streams = 0
            self.first_token_ms.clear()
            self.total_ms.clear()
            self.error_kinds.clear()
            self.notes.clear()


def _percentiles(values: Iterable[int]) -> dict[str, int | None]:
    data = sorted(int(item) for item in values)
    if not data:
        return {'count': 0, 'p50': None, 'p95': None, 'max': None}

    def pick(ratio: float) -> int:
        index = min(len(data) - 1, max(0, int(round(ratio * (len(data) - 1)))))
        return data[index]

    return {'count': len(data), 'p50': pick(0.5), 'p95': pick(0.95), 'max': data[-1]}


class ModelsCache:
    """按 variant 缓存的模型目录（内存，TTL 秒）。

    刻意不落库：模型目录是上游的实时属性，缓存只为挡住客户端的高频轮询。
    """

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def get(self, variant: str, ttl: int) -> list[dict[str, Any]] | None:
        entry = self._entries.get(variant)
        if entry is None:
            return None
        stamp, models = entry
        if time.monotonic() - stamp > max(0, ttl):
            return None
        return models

    def put(self, variant: str, models: list[dict[str, Any]]) -> None:
        self._entries[variant] = (time.monotonic(), models)

    def clear(self) -> None:
        self._entries.clear()


@dataclass
class GatewayService:
    settings: Settings
    db: Database
    store: Any
    keys: gateway_auth.ApiKeyService
    pool: gateway_pool.AccountPool
    upstream: gateway_upstream.UpstreamClient
    logs: gateway_logstore.RequestLogStore
    prefs: gateway_settings.GatewaySettingsStore
    retention: gateway_retention.LogRetention
    metrics: GatewayMetrics = field(default_factory=GatewayMetrics)
    models_cache: 'ModelsCache' = field(default_factory=lambda: ModelsCache())
    _retention_task: asyncio.Task | None = field(default=None, repr=False)

    @classmethod
    def create(
        cls,
        settings: Settings,
        db: Database,
        store: Any,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> 'GatewayService':
        logs = gateway_logstore.RequestLogStore(db)
        prefs = gateway_settings.GatewaySettingsStore(db)
        return cls(
            settings=settings,
            db=db,
            store=store,
            keys=gateway_auth.ApiKeyService(db, settings),
            pool=gateway_pool.AccountPool(store, settings),
            upstream=gateway_upstream.UpstreamClient(settings, transport=transport),
            logs=logs,
            prefs=prefs,
            retention=gateway_retention.LogRetention(logs, prefs),
        )

    def now_ms(self, started: float) -> int:
        return int(max(0.0, (time.monotonic() - started) * 1000))

    # ── 生命周期 ─────────────────────────────────────────
    def start_background(self) -> None:
        """启动日志保留清理循环（必须在运行中的事件循环里调用）。

        只在真正跑服务时启动（`main` 的 lifespan）；测试注入的 Runtime 直接构造，
        不会拉起后台任务，避免事件循环关闭后遗留 task。
        """
        if self._retention_task is None or self._retention_task.done():
            self._retention_task = asyncio.create_task(self.retention.run_forever())

    async def aclose(self) -> None:
        task, self._retention_task = self._retention_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        await self.upstream.aclose()
