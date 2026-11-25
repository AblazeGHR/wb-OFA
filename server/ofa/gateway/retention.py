"""日志保留：启动时与每天 03:00 清理过期 `request_logs` / `usage_*`。

- 保留天数读 `gateway.logRetentionDays`（1..365，默认 90），每次清理时**重新读**，
  改配置不必重启；
- 清理失败（库锁、磁盘满、配置坏）只记 warning，绝不阻断服务或请求路径；
- 时间口径：`request_logs.ts` 是本地时区 ISO 串，截到秒比较；日/时聚合按
  `YYYY-MM-DD` / `YYYY-MM-DDTHH` 前缀比较；边界「严格小于」→ 正好在边界上的保留。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Callable

from .logstore import RequestLogStore
from .settings_store import GatewaySettingsStore

log = logging.getLogger(__name__)

#: 每天清理时刻（本地时间，24 小时制）。
CLEANUP_HOUR = 3
CLEANUP_MINUTE = 0


def next_run_at(now: datetime) -> datetime:
    """下一次 03:00（严格晚于 `now`）。"""
    target = now.replace(hour=CLEANUP_HOUR, minute=CLEANUP_MINUTE, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


class LogRetention:
    """过期清理器：可单次调用（测试/运维），也可在后台按日循环。"""

    def __init__(
        self,
        logs: RequestLogStore,
        prefs: GatewaySettingsStore,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.logs = logs
        self.prefs = prefs
        self._clock = clock or (lambda: datetime.now().astimezone())

    def purge_once(self, now: datetime | None = None) -> dict[str, int]:
        """按当前保留天数清理一次，返回各表删除行数（失败时返回空 dict）。"""
        moment = now or self._clock()
        try:
            days = int(self.prefs.log_retention_days())
        except Exception:  # noqa: BLE001 - 配置读失败按默认保留期继续
            days = 90
        cutoff = moment - timedelta(days=max(1, days))
        try:
            deleted = self.logs.purge_before(
                ts=cutoff.strftime('%Y-%m-%dT%H:%M:%S'),
                day=cutoff.strftime('%Y-%m-%d'),
                hour=cutoff.strftime('%Y-%m-%dT%H'),
            )
        except Exception as exc:  # noqa: BLE001 - 清理失败不能影响服务
            log.warning('日志清理失败 days=%s err=%s', days, type(exc).__name__)
            return {}
        if any(deleted.values()):
            log.info('日志已清理 days=%s %s', days, deleted)
        return deleted

    async def run_forever(self) -> None:
        """启动先清一次，之后每天 03:00 清一次（取消时安静退出）。"""
        self.purge_once()
        while True:
            delay = max(1.0, (next_run_at(self._clock()) - self._clock()).total_seconds())
            await asyncio.sleep(delay)
            self.purge_once()
