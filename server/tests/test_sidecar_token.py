"""sidecar 访问 token：生成 / 注入 env / 请求头 / 外部共享 / 不落日志。"""
from __future__ import annotations

import dataclasses
import logging

import httpx
import pytest
import respx

from ofa.config import Settings
from ofa.sidecar.client import SidecarClient, SidecarError
from ofa.sidecar.supervisor import SidecarSupervisor
from tests.conftest import async_client
from tests.test_sidecar_supervisor import FakeClient, FakeProc

BASE = 'http://127.0.0.1:7871'
DOWN = SidecarError('sidecar_unavailable', 'down', status=503)


def _binary(tmp_path):
    path = tmp_path / 'ofa-sidecar.exe'
    path.write_bytes(b'dummy')
    return path


async def test_generated_token_is_injected_into_child_env(settings, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    config = dataclasses.replace(
        settings, sidecar_autostart=True, sidecar_bin=_binary(tmp_path)
    )
    captured: dict = {}

    def spawn(command, env):
        captured['command'] = command
        captured['env'] = env
        return FakeProc()

    client = FakeClient([DOWN, {'ok': True, 'coreVersion': 'test'}])
    supervisor = SidecarSupervisor(config, client, spawn=spawn)
    assert await supervisor.start() is True

    token = captured['env']['OFA_SIDECAR_TOKEN']
    assert len(token) >= 32
    assert client.token == token
    # 只进环境与内存：日志、info() 都不能出现
    assert token not in caplog.text
    assert 'token' not in supervisor.info()


async def test_external_mode_uses_env_token(settings) -> None:
    config = dataclasses.replace(
        settings, sidecar_autostart=False, sidecar_token='env-shared-token-123'
    )
    client = FakeClient()
    supervisor = SidecarSupervisor(
        config, client, spawn=lambda command, env: pytest.fail('不应拉起进程')
    )
    assert await supervisor.start() is False
    assert client.token == 'env-shared-token-123'


async def test_external_mode_without_token_keeps_none(settings) -> None:
    config = dataclasses.replace(settings, sidecar_autostart=False, sidecar_token=None)
    client = FakeClient()
    supervisor = SidecarSupervisor(
        config, client, spawn=lambda command, env: pytest.fail('不应拉起进程')
    )
    assert await supervisor.start() is False
    assert client.token is None


async def test_client_sends_token_header(settings) -> None:
    config = dataclasses.replace(settings, sidecar_token='tok-header-abcdef')
    client = SidecarClient(config)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f'{BASE}/health').mock(
            return_value=httpx.Response(200, json={'ok': True})
        )
        await client.health()
    assert route.calls.last.request.headers['X-OFA-Sidecar-Token'] == 'tok-header-abcdef'


async def test_client_without_token_has_no_header(settings) -> None:
    client = SidecarClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f'{BASE}/health').mock(
            return_value=httpx.Response(200, json={'ok': True})
        )
        await client.health()
    assert 'x-ofa-sidecar-token' not in route.calls.last.request.headers


async def test_api_never_exposes_sidecar_token(make_app, settings) -> None:
    config = dataclasses.replace(settings, sidecar_token='tok-should-stay-internal')
    app, _ = make_app(config)
    async with async_client(app) as client:
        health = await client.get('/api/health')
        settings_response = await client.get('/api/settings')
    blob = health.text + settings_response.text
    assert 'tok-should-stay-internal' not in blob


def test_settings_reads_token_from_env() -> None:
    settings = Settings.from_env(env={'OFA_SIDECAR_TOKEN': 'from-env-token'})
    assert settings.sidecar_token == 'from-env-token'


async def test_start_twice_keeps_existing_token(settings, tmp_path) -> None:
    config = dataclasses.replace(
        settings, sidecar_autostart=True, sidecar_bin=_binary(tmp_path)
    )
    spawns: list[dict[str, str]] = []

    def spawn(command, env):
        spawns.append(env)
        return FakeProc()

    client = FakeClient([DOWN, {'ok': True}, {'ok': True}])
    supervisor = SidecarSupervisor(config, client, spawn=spawn)
    assert await supervisor.start() is True
    token = client.token

    # 运行中再次 start：只做 health 探测，不重新生成 token、不再拉起进程
    assert await supervisor.start() is True
    assert client.token == token
    assert len(spawns) == 1
