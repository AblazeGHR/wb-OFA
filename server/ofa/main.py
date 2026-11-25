"""FastAPI 应用工厂：路由注册、错误体、静态托管、生命周期。

`web/dist` 存在时挂在 `/`（M1 只做托管，前端本身在另一个里程碑）。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from .api import accounts as accounts_api
from .api import auth as auth_api
from .api import checkin as checkin_api
from .api import health as health_api
from .api import jobs as jobs_api
from .api import rotate as rotate_api
from .api import settings as settings_api
from .api import switch as switch_api
from .api.deps import require_admin
from .api.errors import install_exception_handlers
from .config import Settings
from .runtime import Runtime
from .security import install_log_redaction

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, runtime: Runtime | None = None) -> FastAPI:
    """构造应用。`runtime` 仅供测试注入（注入时生命周期不负责关闭它）。"""
    resolved = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_runtime = runtime is None
        active = runtime or Runtime.create(resolved)
        app.state.runtime = active
        install_log_redaction()
        log.info('OFA 启动：data=%s', resolved.data_dir)
        if owns_runtime:
            await active.start()  # 调度器随服务启停
        try:
            yield
        finally:
            if owns_runtime:
                await active.aclose()
                log.info('OFA 已停止')

    app = FastAPI(title='OFA', version=resolved.version, lifespan=lifespan)
    install_exception_handlers(app)

    guarded = [Depends(require_admin)]
    app.include_router(health_api.router, prefix='/api', dependencies=guarded)
    app.include_router(accounts_api.router, prefix='/api', dependencies=guarded)
    app.include_router(auth_api.router, prefix='/api', dependencies=guarded)
    app.include_router(jobs_api.router, prefix='/api', dependencies=guarded)
    app.include_router(checkin_api.router, prefix='/api', dependencies=guarded)
    app.include_router(settings_api.router, prefix='/api', dependencies=guarded)
    app.include_router(switch_api.router, prefix='/api', dependencies=guarded)
    app.include_router(rotate_api.router, prefix='/api', dependencies=guarded)

    _mount_web(app, resolved)
    return app


def _mount_web(app: FastAPI, settings: Settings) -> None:
    dist = Path(settings.web_dist)
    if (dist / 'index.html').is_file():
        app.mount('/', StaticFiles(directory=str(dist), html=True), name='web')
        log.info('静态托管：%s', dist)


# `uvicorn ofa.main:app` 用；真正建库发生在 lifespan 里，import 本身无副作用。
app = create_app()
