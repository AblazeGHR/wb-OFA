"""统计服务：缓存快照 + 后台扫描 + 状态（供 router 与测试共用）。

不依赖 FastAPI：路由只是薄壳。扫描在线程里跑（`asyncio.to_thread`），
事件循环只做快照替换，因此 API 始终读内存快照（<100ms）。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from ..config import Settings
from ..ids import now_iso
from . import aggregate
from . import sources as source_defs
from .scanner import CACHE_VERSION, FileEntry, ScanReport, TokenStatsScanner

log = logging.getLogger(__name__)

CACHE_FILENAME = 'tokenstats-cache.json'


class TokenStatsService:
    def __init__(
        self,
        scanner: TokenStatsScanner,
        sources: Iterable[source_defs.SourceSpec],
        *,
        cache_path: Path | None = None,
    ) -> None:
        self.scanner = scanner
        self.sources = list(sources)
        self.cache_path = Path(cache_path) if cache_path is not None else scanner.cache_path
        self._lock = threading.RLock()
        self._snapshot = aggregate.Snapshot()
        self._loaded = False
        self._scanning = False
        self._last_report: ScanReport | None = None
        self._rebuilt = False
        self._task: asyncio.Task | None = None
        self._last_error = ''

    # ── 构造 ─────────────────────────────────────────────
    @classmethod
    def default(
        cls,
        settings: Settings,
        *,
        home: Path | None = None,
        specs: Sequence[source_defs.SourceSpec] | None = None,
    ) -> 'TokenStatsService':
        resolved = list(specs) if specs is not None else source_defs.default_sources(home)
        cache_path = Path(settings.data_dir) / CACHE_FILENAME
        scanner = TokenStatsScanner(cache_path, resolved)
        return cls(scanner, resolved, cache_path=cache_path)

    # ── 快照 ─────────────────────────────────────────────
    def ensure_loaded(self) -> None:
        """首次访问时把缓存读进内存（损坏则留空并标记，等后台重扫）。"""
        with self._lock:
            if self._loaded:
                return
            try:
                entries, meta = self.scanner.load_state()
            except Exception as exc:  # noqa: BLE001 - 缓存坏了不能拖垮 API
                entries, meta = {}, {'rebuilt': True}
                log.warning('tokenstats 缓存读取失败 err=%s', type(exc).__name__)
            self._snapshot = aggregate.build_snapshot(entries)
            self._loaded = True
            self._rebuilt = bool(meta.get('rebuilt'))

    def snapshot(self) -> aggregate.Snapshot:
        with self._lock:
            return self._snapshot

    def _entries(self) -> dict[str, FileEntry]:
        return dict(getattr(self.scanner, 'last_entries', {}) or {})

    # ── 扫描 ─────────────────────────────────────────────
    def scan_sync(self, progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
        """同步扫描（测试/线程里调用）；完成后原子替换快照。"""
        with self._lock:
            if self._scanning:
                return {'skipped': True, 'reason': 'scan in progress'}
            self._scanning = True
        try:
            report = self.scanner.scan(progress=progress)
            snapshot = aggregate.build_snapshot(self._entries(), generated_at=None)
            with self._lock:
                self._snapshot = snapshot
                self._last_report = report
                self._loaded = True
                self._last_error = ''
                self._rebuilt = report.cache_rebuilt
            return report.to_dict()
        except Exception as exc:  # noqa: BLE001 - 扫描失败保留旧快照
            with self._lock:
                self._last_error = f'{type(exc).__name__}: {exc}'[:300]
            log.warning('tokenstats 扫描失败 err=%s', type(exc).__name__)
            raise
        finally:
            with self._lock:
                self._scanning = False

    async def refresh(self) -> dict[str, Any]:
        """异步扫描：放线程里跑，避免阻塞事件循环。"""
        return await asyncio.to_thread(self.scan_sync)

    def start_background(self) -> None:
        """没有 job 服务时的兜底：起一个后台 asyncio 任务。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._task
        if task is not None and not task.done():
            return
        self._task = loop.create_task(self._background_scan())

    async def _background_scan(self) -> None:
        try:
            await self.refresh()
        except Exception:  # noqa: BLE001 - 后台失败只记录
            pass

    async def ensure_background_scan(self) -> None:
        """首次访问且缓存为空时触发一次后台扫描（不阻塞本次请求）。"""
        self.ensure_loaded()
        with self._lock:
            need = self._snapshot.is_empty() and not self._scanning
        if need:
            self.start_background()

    async def aclose(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    # ── 状态 ─────────────────────────────────────────────
    def source_status(self) -> list[dict[str, Any]]:
        snapshot = self.snapshot()
        rows: list[dict[str, Any]] = []
        for spec in self.sources:
            roots = spec.roots
            existing = [root for root in roots if root.is_dir()]
            files = snapshot.source_files.get(spec.key, 0)
            counter = snapshot.by_source.get(spec.key)
            records = counter.records if counter else 0
            if not existing:
                supported, reason = False, 'data dir not found'
            elif files == 0:
                supported, reason = False, 'no session files'
            elif records == 0:
                supported, reason = False, 'no usage fields'
            else:
                supported, reason = True, ''
            rows.append(
                {
                    'key': spec.key,
                    'kind': spec.kind,
                    'supported': supported,
                    'reason': reason,
                    'files': files,
                    'records': records,
                }
            )
        return rows

    def status(self) -> dict[str, Any]:
        snapshot = self.snapshot()
        with self._lock:
            scanning = self._scanning
            report = self._last_report
            last_error = self._last_error
            rebuilt = self._rebuilt
        cache_size = 0
        cache_age: int | None = None
        try:
            stat = self.cache_path.stat()
            cache_size = int(stat.st_size)
            cache_age = max(0, int(time.time() - stat.st_mtime))
        except OSError:
            pass
        return {
            'ready': bool(self._loaded) and not snapshot.is_empty(),
            'loaded': bool(self._loaded),
            'scanning': scanning,
            'cacheRebuilt': rebuilt,
            'cache': {
                'file': CACHE_FILENAME,
                'exists': self.cache_path.is_file(),
                'sizeBytes': cache_size,
                'ageSec': cache_age,
                'version': CACHE_VERSION,
            },
            'lastScan': report.to_dict() if report is not None else None,
            'lastError': last_error,
            'sources': self.source_status(),
            'totals': aggregate.counters_dict(snapshot.totals),
            'files': snapshot.files,
            'generatedAt': snapshot.generated_at or None,
            'checkedAt': now_iso(),
        }
