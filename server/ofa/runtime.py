"""运行时装配：把 DB、账号库、登录、积分、任务接成一个对象。

API 层与 CLI 都只依赖 `Runtime`，避免各处自己 new 客户端导致连接/缓存打架。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .accounts.login import LoginService
from .accounts.store import AccountStore
from .config import Settings
from .db import Database
from .gateway.service import GatewayService
from .jobs import JobService
from .tencent.auth import AuthClient
from .tencent.credits import CreditsClient, CreditsService


@dataclass
class Runtime:
    settings: Settings
    db: Database
    store: AccountStore
    auth: AuthClient
    credits: CreditsService
    jobs: JobService
    login: LoginService
    gateway: GatewayService
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    def create(cls, settings: Settings) -> 'Runtime':
        settings.ensure_dirs()
        db = Database(settings.db_path, settings.migrations_dir)
        db.migrate()
        store = AccountStore(db, settings)
        auth = AuthClient(settings)
        credits = CreditsService(store, settings, CreditsClient(settings, auth))
        jobs = JobService(db, settings)
        jobs.recover_stale()
        login = LoginService(db, store, settings, auth)
        gateway = GatewayService.create(settings, db, store)
        return cls(
            settings=settings,
            db=db,
            store=store,
            auth=auth,
            credits=credits,
            jobs=jobs,
            login=login,
            gateway=gateway,
        )

    def uptime_sec(self) -> int:
        return int(max(0.0, time.monotonic() - self.started_at))

    async def aclose(self) -> None:
        """关闭顺序：任务 → 网关上游 → 登录上游 → DB。退出期异常不向外抛。"""
        import contextlib

        with contextlib.suppress(Exception):
            await self.jobs.shutdown()
        with contextlib.suppress(Exception):
            await self.gateway.aclose()
        with contextlib.suppress(Exception):
            await self.auth.aclose()
        self.db.close()
