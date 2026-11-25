"""冒烟：真实 uvicorn 进程内启动 + CLI 与 API 一致（本机端口，不访问外网）。"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn

from ofa.config import Settings
from ofa.main import create_app
from ofa.runtime import Runtime


def start_server(settings: Settings):
    app = create_app(settings)
    config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning')
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline:
            raise AssertionError('uvicorn 未能在 20s 内启动')
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, port


def seed_account(settings: Settings) -> str:
    runtime = Runtime.create(settings)
    try:
        account = runtime.store.upsert_login(
            variant='cn',
            uid='u-12345678',
            nickname='Ablaze',
            enterprise_id='',
            token_expires_at=None,
            secrets={'access_token': 'tok-e2e-abcdef123456', 'uid': 'u-12345678'},
        )
        return account['id']
    finally:
        asyncio.run(runtime.aclose())


def test_serve_health_accounts_and_cli_consistency(settings: Settings) -> None:
    account_id = seed_account(settings)
    server, thread, port = start_server(settings)
    base_url = f'http://127.0.0.1:{port}'
    try:
        with httpx.Client(base_url=base_url, timeout=10) as client:
            health = client.get('/api/health')
            accounts = client.get('/api/accounts')
        assert health.status_code == 200
        assert health.json()['ok'] is True
        assert accounts.status_code == 200
        payload = accounts.json()
        assert [item['id'] for item in payload['accounts']] == [account_id]
        assert payload['accounts'][0]['uidMasked'] == 'u***5678'

        env = dict(os.environ)
        env.update(
            {
                'OFA_DATA_DIR': str(settings.data_dir),
                'OFA_HOST': '127.0.0.1',
                'OFA_PORT': str(port),
            }
        )
        completed = subprocess.run(
            [sys.executable, '-m', 'ofa.cli', 'accounts', 'list', '--json'],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert completed.returncode == 0, completed.stderr
        cli_payload = json.loads(completed.stdout)
        assert cli_payload['accounts'] == payload['accounts']
        assert 'tok-e2e-abcdef123456' not in completed.stdout

        status = subprocess.run(
            [sys.executable, '-m', 'ofa.cli', 'status', '--json'],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert status.returncode == 0, status.stderr
        assert json.loads(status.stdout)['accountCount'] == 1
    finally:
        server.should_exit = True
        thread.join(timeout=20)


def test_console_script_is_installed() -> None:
    scripts = Path(sys.executable).parent
    candidates = [scripts / 'ofa.exe', scripts / 'ofa']
    assert any(path.exists() for path in candidates), f'未找到 ofa 控制台脚本：{scripts}'


def test_scheduler_starts_and_stops_with_server(settings: Settings, caplog) -> None:
    """`ofa serve` 生命周期内调度器随服务启停（真实 uvicorn + lifespan）。"""
    import logging

    caplog.set_level(logging.INFO)
    server, thread, port = start_server(settings)
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=10) as client:
            assert client.get('/api/health').json()['ok'] is True
            body = client.get('/api/settings').json()
            assert body['scheduler']['checkin']['enabled'] is True
    finally:
        server.should_exit = True
        thread.join(timeout=20)

    assert '调度器已启动' in caplog.text
    assert '调度器已停止' in caplog.text
