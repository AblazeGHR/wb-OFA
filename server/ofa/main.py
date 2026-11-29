"""FastAPI 应用工厂：路由注册、错误体、静态托管、生命周期。

`web/dist` 存在时挂在 `/`（M1 只做托管，前端本身在另一个里程碑）。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import accounts as accounts_api
from .api import auth as auth_api
from .api import checkin as checkin_api
from .api import gateway_admin as api_gateway_admin
from .api import health as health_api
from .api import jobs as jobs_api
from .api import rate_limits as rate_limits_api
from .api import rotate as rotate_api
from .api import session_links as session_links_api
from .api import settings as settings_api
from .api import switch as switch_api
from .api import system as system_api
from .api.deps import require_admin
from .api.errors import ApiError, install_exception_handlers
from .config import Settings
from .middleware import BodyLimitMiddleware, SecurityHeadersMiddleware, StaticCacheMiddleware
from .gateway import admin as gateway_settings_admin
from .gateway import router as gateway_router
from .runtime import Runtime
from .security import install_log_redaction
from .tokenstats import router as tokenstats_router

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
        if owns_runtime:
            # 日志保留：启动先清一次，之后每天 03:00 再清（失败不阻断服务）。
            active.gateway.start_background()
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
    # 顺序：请求体上限在内、安全头在外（413 也要带 nosniff）
    app.add_middleware(
        BodyLimitMiddleware,
        api_limit=resolved.max_api_body_bytes,
        gateway_limit=resolved.max_gateway_body_bytes,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    # 静态缓存策略：哈希资源 immutable，index.html no-store（防止旧 chunk 404 白屏）。
    app.add_middleware(StaticCacheMiddleware)

    guarded = [Depends(require_admin)]
    app.include_router(health_api.router, prefix='/api', dependencies=guarded)
    app.include_router(accounts_api.router, prefix='/api', dependencies=guarded)
    app.include_router(auth_api.router, prefix='/api', dependencies=guarded)
    app.include_router(jobs_api.router, prefix='/api', dependencies=guarded)
    app.include_router(checkin_api.router, prefix='/api', dependencies=guarded)
    app.include_router(settings_api.router, prefix='/api', dependencies=guarded)
    app.include_router(system_api.router, prefix='/api', dependencies=guarded)
    app.include_router(switch_api.router, prefix='/api', dependencies=guarded)
    app.include_router(session_links_api.router, prefix='/api', dependencies=guarded)
    app.include_router(rotate_api.router, prefix='/api', dependencies=guarded)

    # 网关管理面（密钥/日志/统计/模型/测试台）：独立模块，统一挂 /api + 管理端鉴权。
    app.include_router(api_gateway_admin.router, prefix='/api', dependencies=guarded)
    # 网关配置（模型别名/日志保留）：独立小模块，路径自带 /gateway 前缀。
    app.include_router(gateway_settings_admin.router, prefix='/api', dependencies=guarded)
    # 模型限额台账：模块自带 require_admin 与 `/rate-limits` 路径（同 tokenstats 的写法），
    # 数据只来自网关自己的内存留痕，不扫客户端日志（见 ofa/api/rate_limits.py 顶部说明）。
    app.include_router(rate_limits_api.router, prefix='/api')
    # 本机 Token 统计：独立模块自带 /api 前缀与 require_admin。
    tokenstats_router.install(app)

    # `/v1/*` 用网关密钥鉴权（每个端点自己依赖 `require_api_key`），
    # 与管理端 `OFA_ADMIN_TOKEN` 是两套凭据（docs/ARCHITECTURE.md §6）。
    app.include_router(gateway_router.router, prefix='/v1')

    _mount_web(app, resolved)
    return app


def _mount_web(app: FastAPI, settings: Settings) -> None:
    """SPA 托管：`/assets` 走静态文件，其余 GET 深链回退 `index.html`。

    不能把 `StaticFiles(html=True)` 直接挂 `/`：那样 `/accounts`、`/tasks` 会
    在静态目录里找不到文件并返回 404（web 联调实测），而不是交给前端路由。
    `/api/*`、`/v1/*` 保持 JSON 语义，绝不回 HTML。
    """
    dist = Path(settings.web_dist).resolve()
    index = dist / 'index.html'
    if not index.is_file():
        return
    assets = dist / 'assets'
    if assets.is_dir():
        app.mount('/assets', StaticFiles(directory=str(assets)), name='assets')

    @app.get('/{full_path:path}', include_in_schema=False)
    def spa_fallback(full_path: str) -> FileResponse:
        if full_path in ('api', 'v1') or full_path.startswith(('api/', 'v1/')):
            raise ApiError(404, 'not_found', '接口不存在')
        if full_path:
            candidate = (dist / full_path).resolve()
            try:
                candidate.relative_to(dist)
            except ValueError:
                raise ApiError(404, 'not_found', '路径不存在') from None
            if candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index)

    log.info('静态托管：%s（SPA fallback，assets=%s）', dist, assets.is_dir())


# `uvicorn ofa.main:app` 用；真正建库发生在 lifespan 里，import 本身无副作用。
app = create_app()
