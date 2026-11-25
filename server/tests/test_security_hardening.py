"""安全加固：反代头防线、请求体上限、安全响应头。"""
from __future__ import annotations

import dataclasses
import logging

import pytest

from tests.conftest import async_client
from tests.test_spa import make_dist


# ── 反代头 ─────────────────────────────────────────────
@pytest.mark.parametrize(
    ('name', 'value'),
    [
        ('X-Forwarded-For', '203.0.113.7'),
        ('X-Real-IP', '203.0.113.7'),
        ('Forwarded', 'for=203.0.113.7'),
    ],
)
async def test_proxy_headers_require_admin_token(client, name: str, value: str) -> None:
    response = await client.get('/api/accounts', headers={name: value})
    assert response.status_code == 401
    assert response.json()['error']['code'] == 'proxy_requires_admin_token'


async def test_loopback_without_proxy_headers_still_works(client) -> None:
    response = await client.get('/api/accounts')
    assert response.status_code == 200


async def test_proxy_headers_allowed_when_admin_token_configured(make_app, settings) -> None:
    secured = dataclasses.replace(settings, admin_token='admintoken-123')
    app, _ = make_app(secured)
    async with async_client(app) as client:
        ok = await client.get(
            '/api/accounts',
            headers={'X-Forwarded-For': '203.0.113.7', 'Authorization': 'Bearer admintoken-123'},
        )
        assert ok.status_code == 200
        missing = await client.get('/api/accounts', headers={'X-Forwarded-For': '203.0.113.7'})
        assert missing.status_code == 401
        assert missing.json()['error']['code'] == 'unauthorized'


async def test_proxy_warning_logged_only_once(client, caplog, monkeypatch) -> None:
    from ofa.api import deps

    monkeypatch.setattr(deps, '_proxy_warning_emitted', False)
    caplog.set_level(logging.WARNING)
    await client.get('/api/accounts', headers={'X-Forwarded-For': '203.0.113.7'})
    await client.get('/api/accounts', headers={'Forwarded': 'for=203.0.113.8'})
    assert caplog.text.count('反向代理头') == 1


# ── 请求体上限 ─────────────────────────────────────────
def limited_settings(settings):
    return dataclasses.replace(
        settings, max_api_body_bytes=64, max_gateway_body_bytes=128
    )


async def test_api_body_over_limit_413(settings, make_app) -> None:
    app, _ = make_app(limited_settings(settings))
    async with async_client(app) as client:
        response = await client.put('/api/settings', content=b'x' * 65)
    assert response.status_code == 413
    body = response.json()
    assert body['error']['code'] == 'request_too_large'
    assert body['error']['details']['limitBytes'] == 64
    # 安全头中间件在 413 上也生效
    assert response.headers.get('x-content-type-options') == 'nosniff'


async def test_api_body_at_limit_is_not_rejected(settings, make_app) -> None:
    app, _ = make_app(limited_settings(settings))
    async with async_client(app) as client:
        response = await client.put('/api/settings', content=b'x' * 64)
    assert response.status_code != 413


async def test_gateway_body_limit_is_32mb_default_and_uses_path(settings, make_app) -> None:
    app, _ = make_app(limited_settings(settings))
    async with async_client(app) as client:
        over = await client.post('/v1/chat/completions', content=b'x' * 129)
        assert over.status_code == 413
        # /v1 用协议原生错误体（OpenAI 形状），没有管理端 details
        assert over.json()['error']['code'] == 'request_too_large'

        under = await client.post('/v1/chat/completions', content=b'x' * 100)
        assert under.status_code != 413  # 100 > api 64，但在 v1 的 128 以内


async def test_chunked_body_over_limit_413(settings, make_app) -> None:
    app, _ = make_app(limited_settings(settings))

    async def chunks():
        for _ in range(6):
            yield b'x' * 10
        yield b'x' * 5

    async with async_client(app) as client:
        response = await client.put('/api/settings', content=chunks())
    assert response.status_code == 413
    assert response.json()['error']['code'] == 'request_too_large'


async def test_chunked_body_under_limit_passes(settings, make_app) -> None:
    app, _ = make_app(limited_settings(settings))

    async def chunks():
        yield b'x' * 30
        yield b'x' * 30

    async with async_client(app) as client:
        response = await client.put('/api/settings', content=chunks())
    assert response.status_code != 413


def test_default_body_limits() -> None:
    from ofa.config import Settings

    settings = Settings(data_dir='unused')
    assert settings.max_api_body_bytes == 1024 * 1024
    assert settings.max_gateway_body_bytes == 32 * 1024 * 1024


# ── 安全响应头 ─────────────────────────────────────────
async def test_html_gets_csp_and_related_headers(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        for path in ('/', '/accounts'):
            response = await client.get(path)
            assert response.status_code == 200
            assert response.headers['content-security-policy'] == (
                "default-src 'self'; img-src 'self' data:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                "connect-src 'self'"
            )
            assert response.headers['x-content-type-options'] == 'nosniff'
            assert response.headers['referrer-policy'] == 'no-referrer'


async def test_json_gets_nosniff_without_csp(client) -> None:
    response = await client.get('/api/health')
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert 'content-security-policy' not in response.headers
    assert 'referrer-policy' not in response.headers


async def test_asset_gets_nosniff_without_csp(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        response = await client.get('/assets/app.js')
    assert response.status_code == 200
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert 'content-security-policy' not in response.headers


async def test_static_content_is_not_rewritten(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        response = await client.get('/assets/app.js')
    assert response.text == 'console.log("ofa");'
