"""端到端（真实 HTTP）：流式**增量**到达 + 管理 API 不被长连接阻塞。

用两个真实 uvicorn 进程内服务（假上游 + OFA），不用 respx——respx 拦截的是进程内
httpx 传输层，测不到「首块是否先于后续块到达」这种时序性质。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Iterator

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from ofa.config import PACKAGE_ROOT, Settings
from ofa.main import create_app
from ofa.runtime import Runtime

MIGRATIONS = PACKAGE_ROOT / 'migrations'
SEGMENTS = ('第一段', '第二段', '第三段')


def start_server(app) -> tuple[uvicorn.Server, threading.Thread, int]:  # noqa: ANN001
    config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning', lifespan='auto')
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


def stop_server(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(timeout=20)


def build_fake_upstream() -> FastAPI:
    app = FastAPI()

    @app.post('/v2/chat/completions')
    async def chat() -> StreamingResponse:  # noqa: ANN202
        async def generate():
            for index, text in enumerate(SEGMENTS):
                payload = {
                    'id': 'chatcmpl-e2e',
                    'object': 'chat.completion.chunk',
                    'created': 1_700_000_000,
                    'model': 'glm-5.2',
                    'choices': [{'index': 0, 'delta': {'content': text}, 'finish_reason': None}],
                }
                yield f'data: {json.dumps(payload, ensure_ascii=False)}\n\n'.encode('utf-8')
                if index < len(SEGMENTS) - 1:
                    await asyncio.sleep(0.35)
            yield b'data: [DONE]\n\n'

        return StreamingResponse(generate(), media_type='text/event-stream')

    return app


def seed(settings: Settings) -> dict:
    runtime = Runtime.create(settings)
    try:
        # e2e 只测网关：关掉调度任务，避免启动补跑拿着假 token 打上游并把账号
        # 标成 need_relogin（这会让选号 503，且失败与否取决于当前钟点）。
        runtime.settings_store.update(
            {
                'scheduler': {
                    'checkin': {'enabled': False},
                    'keepalive': {'enabled': False},
                    'active': {'enabled': False},
                }
            }
        )
        account = runtime.store.upsert_login(
            variant='cn',
            uid='u-e2e-0001',
            nickname='E2E',
            enterprise_id='',
            token_expires_at=None,
            secrets={'access_token': 'tok-e2e', 'refresh_token': '', 'uid': 'u-e2e-0001'},
        )
        import hashlib

        from ofa.ids import new_id, now_iso

        key = 'sk-e2e-stream-0001'
        key_id = new_id('key')
        with runtime.db.write() as conn:
            conn.execute(
                'INSERT INTO api_keys (id, name, key_hash, prefix, created_at) VALUES (?, ?, ?, ?, ?)',
                (key_id, 'e2e', hashlib.sha256(key.encode()).hexdigest(), key[:8], now_iso()),
            )
        return {'account': account['id'], 'key': key}
    finally:
        asyncio.run(runtime.aclose())


@pytest.fixture
def e2e(settings, monkeypatch) -> Iterator[dict]:
    upstream = build_fake_upstream()
    up_server, up_thread, up_port = start_server(upstream)
    monkeypatch.setenv('OFA_CN_CHAT_BASE', f'http://127.0.0.1:{up_port}')
    seeded = seed(settings)
    app = create_app(settings)
    server, thread, port = start_server(app)
    try:
        yield {'base': f'http://127.0.0.1:{port}', 'key': seeded['key'], 'account': seeded['account']}
    finally:
        stop_server(server, thread)
        stop_server(up_server, up_thread)


async def test_stream_arrives_incrementally_and_admin_stays_responsive(e2e) -> None:
    headers = {'Authorization': f'Bearer {e2e["key"]}'}
    body = {
        'model': 'glm-5.2',
        'messages': [{'role': 'user', 'content': 'stream please'}],
        'stream': True,
    }
    async with httpx.AsyncClient(base_url=e2e['base'], timeout=30) as client:
        started = time.monotonic()
        async with client.stream('POST', '/v1/chat/completions', headers=headers, json=body) as response:
            assert response.status_code == 200
            assert response.headers['content-type'].startswith('text/event-stream')
            iterator = response.aiter_raw()
            first = await iterator.__anext__()
            first_delay = time.monotonic() - started
            assert SEGMENTS[0].encode() in first
            # 上游每段之间睡 0.35s：首块能这么快到，说明没有「先攒完再回放」
            assert first_delay < 0.3, f'首块延迟 {first_delay:.3f}s，疑似整包缓冲'

            # 长连接还开着时，管理 API 必须照常响应（共享事件循环不被阻塞）
            admin_started = time.monotonic()
            health = await client.get('/api/health')
            admin_latency = time.monotonic() - admin_started
            assert health.status_code == 200
            assert admin_latency < 0.5, f'/api/health 被流式请求拖慢到 {admin_latency:.3f}s'

            rest = b''
            async for chunk in iterator:
                rest += chunk
        total = time.monotonic() - started

    payload = first + rest
    for segment in SEGMENTS:
        assert segment.encode() in payload
    assert payload.rstrip().endswith(b'data: [DONE]')
    assert total >= 0.6  # 上游两段间隔合计 ≈0.7s，说明是边收边转


async def test_non_stream_end_to_end(e2e) -> None:
    headers = {'Authorization': f'Bearer {e2e["key"]}'}
    async with httpx.AsyncClient(base_url=e2e['base'], timeout=30) as client:
        response = await client.post(
            '/v1/chat/completions',
            headers=headers,
            json={'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'stream please'}]},
        )
    assert response.status_code == 200
    body = response.json()
    assert body['choices'][0]['message']['content'] == ''.join(SEGMENTS)
    assert body['choices'][0]['finish_reason'] == 'stop'
