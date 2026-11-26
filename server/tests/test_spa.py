"""Web 静态托管：SPA 深链回退 + `/api` `/v1` 保持 JSON/鉴权语义。"""
from __future__ import annotations

from pathlib import Path

from tests.conftest import async_client


def make_dist(settings) -> Path:
    dist = settings.repo_root / 'web' / 'dist'
    (dist / 'assets').mkdir(parents=True, exist_ok=True)
    (dist / 'index.html').write_text('<!doctype html><title>ofa-spa</title>', encoding='utf-8')
    (dist / 'assets' / 'app.js').write_text('console.log("ofa");', encoding='utf-8')
    (dist / 'favicon.ico').write_bytes(b'fake-ico')
    return dist


async def test_deep_links_return_index_html(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        for path in ('/', '/accounts', '/tasks/01HXYZ', '/settings'):
            response = await client.get(path)
            assert response.status_code == 200, path
            assert 'text/html' in response.headers['content-type']
            assert 'ofa-spa' in response.text


async def test_api_paths_never_return_html(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        accounts = await client.get('/api/accounts')
        assert accounts.status_code == 200
        assert accounts.json() == {'accounts': [], 'snapshotAt': accounts.json()['snapshotAt']}

        missing = await client.get('/api/does-not-exist')
        assert missing.status_code == 404
        assert 'application/json' in missing.headers['content-type']
        assert missing.json()['error']['code'] == 'not_found'


async def test_v1_paths_keep_gateway_semantics(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        models = await client.get('/v1/models')
        assert models.status_code == 401
        assert 'ofa-spa' not in models.text

        unknown = await client.get('/v1/does-not-exist')
        assert unknown.status_code == 404
        assert 'application/json' in unknown.headers['content-type']


async def test_assets_and_root_files_are_served(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        asset = await client.get('/assets/app.js')
        assert asset.status_code == 200
        assert 'javascript' in asset.headers['content-type']
        assert 'ofa' in asset.text

        favicon = await client.get('/favicon.ico')
        assert favicon.status_code == 200
        assert favicon.content == b'fake-ico'


async def test_cache_headers_protect_spa_shell(make_app, settings) -> None:
    """index/深链不缓存，哈希资源长缓存：避免旧 index 引用已删除 chunk 导致白屏。"""
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        for path in ('/', '/accounts', '/sessions'):
            response = await client.get(path)
            assert response.status_code == 200
            assert 'no-store' in response.headers['cache-control'], path

        asset = await client.get('/assets/app.js')
        assert asset.status_code == 200
        assert 'immutable' in asset.headers['cache-control']


async def test_path_traversal_is_rejected(make_app, settings) -> None:
    make_dist(settings)
    app, _ = make_app(settings)
    async with async_client(app) as client:
        response = await client.get('/../../etc/passwd')
        # 归一化后要么 404，要么回 index；绝不能读到 dist 之外的文件
        assert response.status_code in (200, 404)
        assert 'root:' not in response.text


async def test_no_dist_keeps_plain_404(app) -> None:
    async with async_client(app) as client:
        response = await client.get('/accounts')
    assert response.status_code == 404
    assert 'ofa-spa' not in response.text
