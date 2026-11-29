"""运行时装配：把 DB、账号库、登录、积分、任务、调度接成一个对象。

API 层与 CLI 都只依赖 `Runtime`，避免各处自己 new 客户端导致连接/缓存打架。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .accounts.checkin import CheckinService
from .accounts.log_limits import LogLimitScanner
from .accounts.login import LoginService
from .accounts.refresh import TokenRefresher
from .accounts.rotate import RotateService
from .accounts.session_links import SessionLinkService
from .accounts.store import AccountStore
from .config import Settings
from .db import Database
from .gateway.service import GatewayService
from .jobs import JobService
from .maintenance import Housekeeping
from .locks import AccountLocks
from .scheduler import Scheduler
from .settings_store import SettingsStore
from .sidecar.client import SidecarClient
from .sidecar.supervisor import SidecarSupervisor
from .tasks import TaskService
from .tencent.auth import AuthClient
from .tencent.checkin import CheckinClient
from .tencent.credits import CreditsClient, CreditsService
from .tencent.refresh import RefreshClient


@dataclass
class Runtime:
    settings: Settings
    db: Database
    store: AccountStore
    auth: AuthClient
    credits: CreditsService
    jobs: JobService
    login: LoginService
    settings_store: SettingsStore
    refresher: TokenRefresher
    checkin: CheckinService
    rotate: RotateService
    session_links: SessionLinkService
    housekeeping: Housekeeping
    tasks: TaskService
    scheduler: Scheduler
    locks: AccountLocks
    gateway: GatewayService
    sidecar: SidecarClient
    sidecar_supervisor: SidecarSupervisor
    log_limits: LogLimitScanner
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    def create(cls, settings: Settings) -> 'Runtime':
        settings.ensure_dirs()
        db = Database(settings.db_path, settings.migrations_dir)
        db.migrate()
        settings_store = SettingsStore(db)
        store = AccountStore(db, settings, stale_sec_provider=settings_store.credits_stale_sec)
        auth = AuthClient(settings)
        credits = CreditsService(
            store,
            settings,
            CreditsClient(settings, auth),
            ttl_provider=settings_store.credits_cache_ttl_sec,
        )
        jobs = JobService(db, settings)
        jobs.recover_stale()
        login = LoginService(db, store, settings, auth)
        locks = AccountLocks()
        refresher = TokenRefresher(store, settings, RefreshClient(settings, auth))
        checkin = CheckinService(
            store,
            settings,
            credits,
            refresher,
            CheckinClient(settings, auth),
            locks,
        )
        gateway = GatewayService.create(settings, db, store)
        sidecar = SidecarClient(settings)
        sidecar_supervisor = SidecarSupervisor(settings, sidecar)
        rotate = RotateService(
            store, settings, settings_store, credits, jobs, sidecar, sidecar_supervisor
        )
        session_links = SessionLinkService(db, store, settings, sidecar)
        housekeeping = Housekeeping(db, settings)
        tasks = TaskService(
            jobs, store, checkin, refresher, locks, rotate=rotate, credits=credits
        )
        scheduler = Scheduler(tasks, settings_store, jobs)
        return cls(
            settings=settings,
            db=db,
            store=store,
            auth=auth,
            credits=credits,
            jobs=jobs,
            login=login,
            settings_store=settings_store,
            refresher=refresher,
            checkin=checkin,
            rotate=rotate,
            session_links=session_links,
            housekeeping=housekeeping,
            tasks=tasks,
            scheduler=scheduler,
            locks=locks,
            gateway=gateway,
            sidecar=sidecar,
            sidecar_supervisor=sidecar_supervisor,
            log_limits=LogLimitScanner(store, log_dir=settings.client_logs_dir),
        )

    def uptime_sec(self) -> int:
        return int(max(0.0, time.monotonic() - self.started_at))

    def sidecar_status(self) -> str:
        """契约 `Health.sidecar`：只有 down / ready 两态。"""
        return self.sidecar_supervisor.status

    async def start(self) -> None:
        """启动后台调度器与 sidecar（仅服务进程需要；测试可自行决定是否调用）。"""
        await self.scheduler.start()
        await self.sidecar_supervisor.start()
        self.housekeeping.start_background()

    async def aclose(self) -> None:
        """关闭顺序：调度器 → sidecar → 任务 → 网关上游 → 登录上游 → DB。退出期异常不向外抛。"""
        import contextlib

        with contextlib.suppress(Exception):
            await self.scheduler.stop()
        self.scheduler.close()
        with contextlib.suppress(Exception):
            await self.housekeeping.aclose()
        with contextlib.suppress(Exception):
            await self.sidecar_supervisor.stop()
        with contextlib.suppress(Exception):
            await self.sidecar.aclose()
        with contextlib.suppress(Exception):
            await self.jobs.shutdown()
        with contextlib.suppress(Exception):
            await self.gateway.aclose()
        with contextlib.suppress(Exception):
            await self.auth.aclose()
        self.db.close()
