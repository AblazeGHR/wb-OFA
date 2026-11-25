"""真实 sidecar 二进制冒烟：/api/clients 转发 + 主服务退出时 sidecar 被终止。

默认使用 `D:/project/wb-OFA-wt-sidecar/sidecar/target/release/ofa-sidecar.exe`，
可用 `OFA_SIDECAR_BIN` 覆盖；二进制不存在时整组跳过（CI/其他机器友好）。
只做只读探测，**不执行任何真实切号**。
"""
from __future__ import annotations

import dataclasses
import os
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from ofa.config import Settings
from ofa.main import create_app

DEFAULT_BIN = Path('D:/project/wb-OFA-wt-sidecar/sidecar/target/release/ofa-sidecar.exe')


def _sidecar_binary() -> Path | None:
    raw = (os.environ.get('OFA_SIDECAR_BIN') or '').strip()
    candidates = [Path(raw)] if raw else []
    candidates.append(DEFAULT_BIN)
    for path in candidates:
        if path.is_file():
            return path
    return None


BINARY = _sidecar_binary()
requires_sidecar = pytest.mark.skipif(BINARY is None, reason='真实 sidecar 二进制不存在')


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _wait_http(url: str, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    return False


@requires_sidecar
def test_real_sidecar_clients_and_graceful_shutdown(settings: Settings) -> None:
    assert BINARY is not None
    sidecar_port = _free_port()
    configured = dataclasses.replace(
        settings,
        sidecar_bin=BINARY,
        sidecar_autostart=True,
        sidecar_port=sidecar_port,
        sidecar_read_timeout_sec=15.0,
    )
    app = create_app(configured)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline:
            raise AssertionError('主服务未能启动')
        time.sleep(0.02)
    main_port = server.servers[0].sockets[0].getsockname()[1]
    base = f'http://127.0.0.1:{main_port}'
    try:
        with httpx.Client(base_url=base, timeout=30) as client:
            health = client.get('/api/health')
            assert health.status_code == 200
            assert health.json()['sidecar'] == 'ready'

            clients = client.get('/api/clients')
            assert clients.status_code == 200
            payload = clients.json()
            assert payload['sidecar'] == 'ready'
            targets = {item['target'] for item in payload['clients']}
            assert targets == {'workbuddy', 'ide', 'cli', 'vscode', 'jetbrains'}
            # 只读探测：不含 token 字段/值（detail 里可能出现 secretKey 名称，如
            # `planning-genie.new.accessTokencn`，那是键名不是凭据）
            assert '"accessToken"' not in clients.text
            assert '"refreshToken"' not in clients.text
            assert 'Bearer ' not in clients.text
    finally:
        server.should_exit = True
        thread.join(timeout=20)

    # 主服务优雅退出后，sidecar 必须被 terminate：端口不再可连
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            httpx.get(f'http://127.0.0.1:{sidecar_port}/health', timeout=0.5)
        except httpx.HTTPError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError('sidecar 未被终止（端口仍可访问）')
