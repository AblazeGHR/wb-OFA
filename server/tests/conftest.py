"""pytest 公共夹具：临时 data 目录、运行时、ASGI 客户端。

约定：
- 每个测试一个独立 `data` 目录（`tmp_path`），绝不碰仓库的 `data/`；
- 所有上游请求必须由测试显式 mock（respx），测试不访问外网；
- 不用 Docker、不用真实端口（除 `test_server_smoke.py` 的本地进程内 uvicorn）。
"""
from __future__ import annotations

import asyncio
from typing import Iterator

import httpx
import pytest

from ofa.config import PACKAGE_ROOT, Settings
from ofa.main import create_app
from ofa.runtime import Runtime

MIGRATIONS = PACKAGE_ROOT / 'migrations'


@pytest.fixture
def settings(tmp_path) -> Settings:
    # sidecar 默认不自动拉起：测试用 respx 直接 mock 内部 HTTP，不依赖真实二进制
    return Settings(
        data_dir=tmp_path / 'data',
        repo_root=tmp_path,
        migrations_dir=MIGRATIONS,
        sidecar_autostart=False,
        switch_poll_sec=0.05,
    )


@pytest.fixture
def runtime(settings: Settings) -> Iterator[Runtime]:
    instance = Runtime.create(settings)
    try:
        yield instance
    finally:
        asyncio.run(instance.aclose())


@pytest.fixture
def app(settings: Settings, runtime: Runtime):
    application = create_app(settings, runtime=runtime)
    # ASGITransport 不跑 lifespan，手工注入运行时（等价于 lifespan 的产物）
    application.state.runtime = runtime
    return application


def async_client(app, host: str = '127.0.0.1') -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(host, 50000))
    return httpx.AsyncClient(transport=transport, base_url='http://ofa.local')


@pytest.fixture
async def client(app) -> Iterator[httpx.AsyncClient]:
    async with async_client(app) as instance:
        yield instance


@pytest.fixture
def make_app():
    """按需构造 app + runtime（用于需要不同配置的测试，如 admin token）。"""
    created: list[Runtime] = []

    def factory(settings: Settings):
        instance = Runtime.create(settings)
        application = create_app(settings, runtime=instance)
        application.state.runtime = instance
        created.append(instance)
        return application, instance

    try:
        yield factory
    finally:
        for instance in created:
            asyncio.run(instance.aclose())


@pytest.fixture
def seed_account(runtime: Runtime):
    """直接往账号库塞一个账号（绕过扫码），返回 Account DTO。"""

    def factory(
        *,
        uid: str = 'u-12345678',
        variant: str = 'cn',
        nickname: str = 'Ablaze',
        access_token: str = 'tok-seed-abcdef123456',
        refresh_token: str = '',
        domain: str = '',
        enterprise_id: str = '',
        token_expires_at: str | None = None,
    ) -> dict:
        return runtime.store.upsert_login(
            variant=variant,
            uid=uid,
            nickname=nickname,
            enterprise_id=enterprise_id,
            token_expires_at=token_expires_at,
            secrets={
                'access_token': access_token,
                'refresh_token': refresh_token,
                'expires_at': None,
                'domain': domain,
                'uid': uid,
                'enterprise_id': enterprise_id,
            },
        )

    return factory
