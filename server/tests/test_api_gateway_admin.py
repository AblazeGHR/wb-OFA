"""网关管理面（`ofa/api/gateway_admin.py`）：密钥、日志、统计、模型目录、测试台。

覆盖：密钥 CRUD/轮换/PATCH 停用/单密钥用量台账，请求日志筛选分页，用量统计聚合，
模型目录回退，测试台流式透传。

测试约束：
- 只挂**临时 app**（`build_router(runtime)`），不依赖 `main.create_app()` 是否已集成；
- 临时 DB（conftest 的 `runtime` 夹具），不联网——上游一律 respx 拦截；
- 密钥明文只在本文件里作为「被测值」出现，断言里也只比较哈希/前缀。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from fastapi import FastAPI

from conftest import async_client
from gateway_helpers import (
    CN_CHAT,
    CN_MODELS,
    CN_V3,
    DONE,
    delta_frame,
    json_error,
    sse_response,
    usage_frame,
)
from ofa.api import gateway_admin
from ofa.api.errors import install_exception_handlers
from ofa.gateway import errors as gateway_errors
from ofa.ids import now_iso

CHAT_BODY = {'model': 'glm-5.2', 'messages': [{'role': 'user', 'content': 'hi'}]}


# ── 夹具 ─────────────────────────────────────────────────
@pytest.fixture
def admin_app(runtime):
    """临时 app：只装本片路由 + 契约错误体处理器（模拟 MA 的 include_router）。"""
    application = FastAPI()
    install_exception_handlers(application)
    application.include_router(gateway_admin.build_router(runtime), prefix='/api')
    return application


@pytest.fixture
async def api(admin_app):
    async with async_client(admin_app) as client:
        yield client


# ── 工具 ─────────────────────────────────────────────────
async def create_key(api, **overrides) -> dict:
    payload = {'name': 'k1', **overrides}
    response = await api.post('/api/keys', json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def seed_log(
    runtime,
    *,
    key_id: str | None = None,
    protocol: str = 'chat',
    model: str | None = 'glm-5.2',
    status_code: int = 200,
    first_token_ms: int | None = None,
    total_ms: int | None = None,
    ts: str | None = None,
    error_code: str | None = None,
) -> int:
    with runtime.db.write() as conn:
        cursor = conn.execute(
            'INSERT INTO request_logs (ts, key_id, account_id, protocol, model, status_code,'
            ' first_token_ms, total_ms, prompt_tokens, completion_tokens, credit, cache_hit,'
            ' client_ip, error_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (
                ts or now_iso(),
                key_id,
                'acc_seed',
                protocol,
                model,
                status_code,
                first_token_ms,
                total_ms if total_ms is not None else (first_token_ms or 0) + 10,
                3,
                4,
                1,
                0,
                '127.0.0.1',
                error_code,
            ),
        )
        return int(cursor.lastrowid)


def seed_usage(
    runtime,
    *,
    day: str,
    key_id: str = '',
    model: str = '',
    requests: int = 1,
    tokens_in: int = 0,
    tokens_out: int = 0,
    credits: int = 0,
) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO usage_daily (day, key_id, model, requests, tokens_in, tokens_out, credits)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?)'
            ' ON CONFLICT(day, key_id, model) DO UPDATE SET'
            ' requests = requests + excluded.requests,'
            ' tokens_in = tokens_in + excluded.tokens_in,'
            ' tokens_out = tokens_out + excluded.tokens_out,'
            ' credits = credits + excluded.credits',
            (day, key_id, model, requests, tokens_in, tokens_out, credits),
        )


def seed_usage_hour(
    runtime, *, hour: str, requests: int = 1, tokens_in: int = 0, tokens_out: int = 0
) -> None:
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO usage_hourly (hour, key_id, model, requests, tokens_in, tokens_out, credits)'
            ' VALUES (?, ?, ?, ?, ?, ?, 0)'
            ' ON CONFLICT(hour, key_id, model) DO UPDATE SET'
            ' requests = requests + excluded.requests,'
            ' tokens_in = tokens_in + excluded.tokens_in,'
            ' tokens_out = tokens_out + excluded.tokens_out',
            (hour, '', 'glm-5.2', requests, tokens_in, tokens_out),
        )


def seed_ip(runtime, *, key_id: str, ip: str, first_seen: str | None = None, last_seen: str | None = None) -> None:
    stamp = now_iso()
    with runtime.db.write() as conn:
        conn.execute(
            'INSERT INTO api_key_ips (key_id, ip, first_seen, last_seen) VALUES (?, ?, ?, ?)'
            ' ON CONFLICT(key_id, ip) DO UPDATE SET last_seen = excluded.last_seen',
            (key_id, ip, first_seen or stamp, last_seen or stamp),
        )


def today_str() -> str:
    return datetime.now().astimezone().date().isoformat()


def day_str(offset: int) -> str:
    return (datetime.now().astimezone().date() - timedelta(days=offset)).isoformat()


def iso_days_ago(days: int) -> str:
    return (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec='seconds')


# ── 密钥：创建 / 哈希 / 视图 ──────────────────────────────
async def test_create_key_returns_secret_exactly_once(api, runtime) -> None:
    created = await create_key(api, name='laptop')
    secret = created['secret']
    assert secret.startswith('sk-ofa-')
    assert len(secret) == len('sk-ofa-') + 40
    view = created['key']
    assert view['name'] == 'laptop'
    assert view['prefix'] == secret[:8]
    assert view['tokensUsed'] == 0
    assert view['disabled'] is False

    # 后续所有读接口都不再出现明文
    listing = await api.get('/api/keys')
    detail = await api.get(f'/api/keys/{view["id"]}')
    assert secret not in listing.text
    assert secret not in detail.text


async def test_create_key_stores_sha256_only(api, runtime) -> None:
    created = await create_key(api, name='hashed')
    secret = created['secret']
    row = runtime.db.query_one('SELECT * FROM api_keys WHERE id = ?', (created['key']['id'],))
    assert row['key_hash'] == hashlib.sha256(secret.encode('utf-8')).hexdigest()
    dumped = json.dumps({key: row[key] for key in row.keys()}, default=str)
    assert secret not in dumped


async def test_key_response_never_contains_hash(api) -> None:
    created = await create_key(api)
    listing = await api.get('/api/keys')
    for body in (created, listing.json()):
        text = json.dumps(body)
        assert 'key_hash' not in text
        assert 'keyHash' not in text
        assert created['key']['prefix'] != created['secret']


async def test_created_key_authenticates_on_gateway(api, runtime) -> None:
    created = await create_key(api, name='auth')
    context = runtime.gateway.keys.authenticate(raw_key=created['secret'], client_ip='127.0.0.1')
    assert context.key_id == created['key']['id']
    assert context.is_admin is False
    assert context.prefix == created['key']['prefix']


async def test_list_keys_orders_newest_first_and_respects_limit(api) -> None:
    first = await create_key(api, name='a')
    second = await create_key(api, name='b')
    body = (await api.get('/api/keys', params={'limit': 2})).json()
    assert [item['name'] for item in body['keys']] == ['b', 'a']
    assert body['snapshotAt']
    assert len(body['keys']) == 2
    assert {item['id'] for item in body['keys']} == {first['key']['id'], second['key']['id']}


async def test_list_keys_limit_bounds(api) -> None:
    assert (await api.get('/api/keys', params={'limit': 0})).status_code == 422
    assert (await api.get('/api/keys', params={'limit': 201})).status_code == 422


async def test_get_key_detail_and_unknown_404(api) -> None:
    created = await create_key(api)
    detail = await api.get(f'/api/keys/{created["key"]["id"]}')
    assert detail.status_code == 200
    assert detail.json()['id'] == created['key']['id']
    missing = await api.get('/api/keys/key_missing')
    assert missing.status_code == 404
    assert missing.json()['error']['code'] == 'key_not_found'


# ── 密钥：删除 / 轮换 ────────────────────────────────────
async def test_delete_key_removes_row_and_ip_records(api, runtime) -> None:
    created = await create_key(api)
    key_id = created['key']['id']
    runtime.gateway.keys.authenticate(raw_key=created['secret'], client_ip='10.1.2.3')
    assert runtime.db.scalar('SELECT COUNT(*) FROM api_key_ips WHERE key_id = ?', (key_id,)) == 1

    response = await api.delete(f'/api/keys/{key_id}')
    assert response.status_code == 200
    assert response.json() == {'deleted': True, 'id': key_id}
    assert runtime.db.scalar('SELECT COUNT(*) FROM api_keys') == 0
    assert runtime.db.scalar('SELECT COUNT(*) FROM api_key_ips') == 0
    with pytest.raises(gateway_errors.GatewayError):
        runtime.gateway.keys.authenticate(raw_key=created['secret'])


async def test_delete_unknown_key_404(api) -> None:
    response = await api.delete('/api/keys/key_missing')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'key_not_found'


async def test_rotate_key_invalidates_old_secret(api, runtime) -> None:
    created = await create_key(api, name='rotate-me')
    key_id = created['key']['id']
    old_secret = created['secret']

    rotated = await api.post(f'/api/keys/{key_id}/rotate')
    assert rotated.status_code == 200
    new_secret = rotated.json()['secret']
    assert new_secret != old_secret
    assert rotated.json()['key']['id'] == key_id
    assert rotated.json()['key']['name'] == 'rotate-me'

    with pytest.raises(gateway_errors.GatewayError) as caught:
        runtime.gateway.keys.authenticate(raw_key=old_secret)
    assert caught.value.status_code == 401
    assert runtime.gateway.keys.authenticate(raw_key=new_secret).key_id == key_id


async def test_rotate_unknown_key_404(api) -> None:
    response = await api.post('/api/keys/key_missing/rotate')
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'key_not_found'


async def test_key_changes_are_audited(api, runtime) -> None:
    created = await create_key(api, name='audited')
    key_id = created['key']['id']
    await api.post(f'/api/keys/{key_id}/rotate')
    await api.delete(f'/api/keys/{key_id}')
    actions = [row['action'] for row in runtime.db.query('SELECT action FROM audit_logs ORDER BY id')]
    assert actions == ['key.create', 'key.rotate', 'key.delete']
    audited = json.dumps([dict(row) for row in runtime.db.query('SELECT * FROM audit_logs')], default=str)
    assert created['secret'] not in audited


# ── 密钥：字段校验 ───────────────────────────────────────
async def test_create_key_rejects_invalid_ip(api) -> None:
    response = await api.post('/api/keys', json={'name': 'bad-ip', 'ipAllowlist': ['10.0.0.300']})
    assert response.status_code == 422
    body = response.json()['error']
    assert body['code'] == 'invalid_request'
    assert body['details']['field'] == 'ipAllowlist'


async def test_create_key_normalizes_cidr_entries(api) -> None:
    created = await create_key(api, ipAllowlist=['10.0.0.5/24', '127.0.0.1', '10.0.0.0/24', '::1'])
    assert created['key']['ipAllowlist'] == ['10.0.0.0/24', '127.0.0.1', '::1']


async def test_create_key_rejects_bad_variant(api) -> None:
    response = await api.post('/api/keys', json={'name': 'bad', 'variantLimit': 'global'})
    assert response.status_code == 422
    assert response.json()['error']['details']['field'] == 'variantLimit'


async def test_create_key_rejects_past_expiry(api) -> None:
    response = await api.post('/api/keys', json={'name': 'past', 'expiresAt': iso_days_ago(1)})
    assert response.status_code == 422
    assert response.json()['error']['details']['field'] == 'expiresAt'


async def test_create_key_accepts_future_expiry(api) -> None:
    created = await create_key(api, expiresAt=(datetime.now().astimezone() + timedelta(days=3)).isoformat())
    assert created['key']['expiresAt'] is not None


async def test_create_key_rejects_out_of_range_numbers(api) -> None:
    for payload, field in (
        ({'name': 'q0', 'tokenQuota': 0}, 'tokenQuota'),
        ({'name': 'q-neg', 'tokenQuota': -5}, 'tokenQuota'),
        ({'name': 'ip0', 'maxIps': 0}, 'maxIps'),
        ({'name': 'ip-big', 'maxIps': 100000}, 'maxIps'),
        ({'name': 'q-str', 'tokenQuota': 'many'}, 'tokenQuota'),
    ):
        response = await api.post('/api/keys', json=payload)
        assert response.status_code == 422, payload
        assert response.json()['error']['details']['field'] == field


async def test_create_key_requires_name(api) -> None:
    response = await api.post('/api/keys', json={'name': '   '})
    assert response.status_code == 422
    assert response.json()['error']['details']['field'] == 'name'


async def test_create_key_dedupes_allowlists(api) -> None:
    created = await create_key(api, modelAllowlist=['glm-5.2', 'glm-5.2', 'kimi-k3'])
    assert created['key']['modelAllowlist'] == ['glm-5.2', 'kimi-k3']


# ── 密钥：限额真的被网关执行 ─────────────────────────────
async def test_ip_allowlist_enforced_by_gateway(api, runtime) -> None:
    created = await create_key(api, ipAllowlist=['192.0.2.0/24'])
    with pytest.raises(gateway_errors.GatewayError) as caught:
        runtime.gateway.keys.authenticate(raw_key=created['secret'], client_ip='10.9.9.9')
    assert caught.value.status_code == 403
    assert caught.value.code == 'ip_not_allowed'
    assert runtime.gateway.keys.authenticate(raw_key=created['secret'], client_ip='192.0.2.9')


async def test_max_ips_enforced_by_gateway(api, runtime) -> None:
    created = await create_key(api, maxIps=1)
    runtime.gateway.keys.authenticate(raw_key=created['secret'], client_ip='10.0.0.1')
    with pytest.raises(gateway_errors.GatewayError) as caught:
        runtime.gateway.keys.authenticate(raw_key=created['secret'], client_ip='10.0.0.2')
    assert caught.value.code == 'ip_not_allowed'
    assert (await api.get(f'/api/keys/{created["key"]["id"]}')).json()['ipCount'] == 1


async def test_model_and_variant_limits_enforced_by_gateway(api, runtime) -> None:
    created = await create_key(api, modelAllowlist=['glm-5.2'], variantLimit='ai')
    context = runtime.gateway.keys.authenticate(raw_key=created['secret'])
    assert context.variant_limit == 'ai'
    assert context.model_allowlist == frozenset({'glm-5.2'})
    runtime.gateway.keys.check_model(context, 'glm-5.2')
    with pytest.raises(gateway_errors.GatewayError) as caught:
        runtime.gateway.keys.check_model(context, 'kimi-k3')
    assert caught.value.code == 'model_not_allowed'


async def test_token_quota_enforced_by_gateway(api, runtime) -> None:
    created = await create_key(api, tokenQuota=10)
    with runtime.db.write() as conn:
        conn.execute('UPDATE api_keys SET tokens_used = 10 WHERE id = ?', (created['key']['id'],))
    with pytest.raises(gateway_errors.GatewayError) as caught:
        runtime.gateway.keys.authenticate(raw_key=created['secret'])
    assert caught.value.status_code == 429
    detail = (await api.get(f'/api/keys/{created["key"]["id"]}')).json()
    assert detail['tokensUsed'] == 10
    assert detail['remainingQuota'] == 0


# ── 日志 ─────────────────────────────────────────────────
async def test_logs_empty_returns_empty_page(api) -> None:
    body = (await api.get('/api/logs')).json()
    assert body == {'logs': [], 'nextCursor': None}


async def test_logs_shape_excludes_bodies(api, runtime) -> None:
    seed_log(runtime, status_code=200, first_token_ms=120, error_code=None)
    body = (await api.get('/api/logs')).json()
    assert body['nextCursor'] is None
    entry = body['logs'][0]
    assert set(entry) == {
        'id', 'ts', 'keyId', 'keyName', 'keyPrefix', 'accountId', 'protocol', 'model',
        'statusCode', 'firstTokenMs', 'totalMs', 'promptTokens', 'completionTokens',
        'credit', 'cacheHit', 'clientIp', 'errorCode',
    }
    assert entry['protocol'] == 'chat'
    assert entry['statusCode'] == 200
    assert entry['firstTokenMs'] == 120
    assert entry['cacheHit'] is False
    text = json.dumps(body)
    for forbidden in ('content', 'messages', 'prompt_text', 'body'):
        assert f'"{forbidden}"' not in text


async def test_logs_join_key_name_and_prefix(api, runtime) -> None:
    created = await create_key(api, name='log-key')
    seed_log(runtime, key_id=created['key']['id'])
    entry = (await api.get('/api/logs', params={'keyId': created['key']['id']})).json()['logs'][0]
    assert entry['keyName'] == 'log-key'
    assert entry['keyPrefix'] == created['key']['prefix']


async def test_logs_filter_by_key_model_and_protocol(api, runtime) -> None:
    first = await create_key(api, name='one')
    second = await create_key(api, name='two')
    seed_log(runtime, key_id=first['key']['id'], model='glm-5.2', protocol='chat')
    seed_log(runtime, key_id=second['key']['id'], model='kimi-k3', protocol='messages')

    by_key = (await api.get('/api/logs', params={'keyId': first['key']['id']})).json()['logs']
    assert len(by_key) == 1 and by_key[0]['model'] == 'glm-5.2'
    by_model = (await api.get('/api/logs', params={'model': 'kimi-k3'})).json()['logs']
    assert len(by_model) == 1 and by_model[0]['protocol'] == 'messages'
    by_protocol = (await api.get('/api/logs', params={'protocol': 'messages'})).json()['logs']
    assert len(by_protocol) == 1


async def test_logs_status_exact_and_class(api, runtime) -> None:
    seed_log(runtime, status_code=200)
    seed_log(runtime, status_code=429, error_code='rate_limit_exceeded')
    seed_log(runtime, status_code=503, error_code='no_account_available')

    exact = (await api.get('/api/logs', params={'status': '429'})).json()['logs']
    assert [item['statusCode'] for item in exact] == [429]
    server = (await api.get('/api/logs', params={'status': '5xx'})).json()['logs']
    assert [item['statusCode'] for item in server] == [503]
    client_errors = (await api.get('/api/logs', params={'status': '4xx'})).json()['logs']
    assert [item['statusCode'] for item in client_errors] == [429]


async def test_logs_pagination_walks_all_rows_without_duplicates(api, runtime) -> None:
    ids = [seed_log(runtime, status_code=200 + index) for index in range(5)]
    seen: list[int] = []
    cursor = ''
    for _ in range(4):
        params = {'limit': 2}
        if cursor:
            params['cursor'] = cursor
        body = (await api.get('/api/logs', params=params)).json()
        seen.extend(item['id'] for item in body['logs'])
        cursor = body['nextCursor'] or ''
        if not cursor:
            break
    assert seen == list(reversed(ids))
    assert len(set(seen)) == 5


async def test_logs_rejects_bad_filters(api) -> None:
    for params in (
        {'status': 'teapot'},
        {'status': '10xx'},
        {'protocol': 'grpc'},
        {'cursor': 'abc'},
    ):
        response = await api.get('/api/logs', params=params)
        assert response.status_code == 422, params
        assert response.json()['error']['code'] == 'invalid_request'


async def test_logs_limit_bounds(api) -> None:
    assert (await api.get('/api/logs', params={'limit': 0})).status_code == 422
    assert (await api.get('/api/logs', params={'limit': 201})).status_code == 422
    assert (await api.get('/api/logs', params={'limit': 200})).status_code == 200


# ── 统计 ─────────────────────────────────────────────────
async def test_stats_overview_empty(api) -> None:
    body = (await api.get('/api/stats/overview')).json()
    today = body['today']
    assert today['requests'] == 0
    assert today['tokens'] == 0
    assert today['credits'] == 0
    assert today['errorRate'] == 0.0
    assert today['firstTokenMs'] == {'count': 0, 'p50': None, 'p95': None, 'max': None}
    assert body['last7Days']['requests'] == 0
    assert body['generatedAt']


async def test_stats_overview_aggregates_usage_and_latency(api, runtime) -> None:
    seed_usage(runtime, day=today_str(), model='glm-5.2', requests=3, tokens_in=10, tokens_out=20, credits=5)
    seed_usage(runtime, day=day_str(1), model='glm-5.2', requests=2, tokens_in=4, tokens_out=6, credits=2)
    for latency in (100, 200, 300, 400):
        seed_log(runtime, first_token_ms=latency)
    seed_log(runtime, status_code=500, first_token_ms=None, error_code='upstream_error')
    seed_log(runtime, ts=iso_days_ago(1), first_token_ms=9_000)

    body = (await api.get('/api/stats/overview')).json()
    today = body['today']
    assert today['requests'] == 3
    assert today['tokensIn'] == 10
    assert today['tokensOut'] == 20
    assert today['tokens'] == 30
    assert today['credits'] == 5
    assert today['logRequests'] == 5
    assert today['errors'] == 1
    assert today['errorRate'] == 0.2
    assert today['firstTokenMs'] == {'count': 4, 'p50': 300, 'p95': 400, 'max': 400}

    week = body['last7Days']
    assert week['requests'] == 5
    assert week['credits'] == 7
    assert week['logRequests'] == 6
    assert week['firstTokenMs']['max'] == 9_000


async def test_stats_daily_fills_missing_days(api, runtime) -> None:
    seed_usage(runtime, day=today_str(), requests=4, tokens_in=1, tokens_out=2, credits=3)
    body = (await api.get('/api/stats/daily', params={'days': 7})).json()
    assert len(body['days']) == 7
    assert body['days'][-1]['day'] == today_str()
    assert body['days'][-1]['requests'] == 4
    assert body['days'][-1]['tokens'] == 3
    assert sum(item['requests'] for item in body['days']) == 4
    assert body['from'] == day_str(6)
    assert [item['day'] for item in body['days']] == sorted(item['day'] for item in body['days'])


async def test_stats_daily_bounds(api) -> None:
    assert (await api.get('/api/stats/daily', params={'days': 0})).status_code == 422
    assert (await api.get('/api/stats/daily', params={'days': 91})).status_code == 422


async def test_stats_hourly_fills_and_bounds(api, runtime) -> None:
    current = datetime.now().astimezone().strftime('%Y-%m-%dT%H')
    seed_usage_hour(runtime, hour=current, requests=2, tokens_in=5, tokens_out=6)
    body = (await api.get('/api/stats/hourly', params={'hours': 3})).json()
    assert len(body['hours']) == 3
    assert body['hours'][-1]['hour'] == current
    assert body['hours'][-1]['requests'] == 2
    assert body['hours'][-1]['tokens'] == 11
    assert body['hours'][-2]['requests'] == 0
    assert (await api.get('/api/stats/hourly', params={'hours': 0})).status_code == 422
    assert (await api.get('/api/stats/hourly', params={'hours': 169})).status_code == 422


async def test_stats_models_groups_and_shares(api, runtime) -> None:
    seed_usage(runtime, day=today_str(), model='glm-5.2', requests=3, tokens_in=10, tokens_out=20, credits=6)
    seed_usage(runtime, day=today_str(), model='kimi-k3', requests=1, tokens_in=2, tokens_out=4, credits=1)
    body = (await api.get('/api/stats/models')).json()
    assert [item['model'] for item in body['models']] == ['glm-5.2', 'kimi-k3']
    assert body['models'][0]['requests'] == 3
    assert body['models'][0]['tokens'] == 30
    assert body['models'][0]['share'] == 0.75
    assert body['models'][1]['share'] == 0.25


async def test_stats_keys_joins_quota(api, runtime) -> None:
    created = await create_key(api, name='metered', tokenQuota=100)
    key_id = created['key']['id']
    seed_usage(
        runtime,
        day=today_str(),
        key_id=key_id,
        model='glm-5.2',
        requests=2,
        tokens_in=5,
        tokens_out=7,
        credits=4,
    )
    with runtime.db.write() as conn:
        conn.execute('UPDATE api_keys SET tokens_used = 12 WHERE id = ?', (key_id,))
    body = (await api.get('/api/stats/keys')).json()
    entry = body['keys'][0]
    assert entry['keyId'] == key_id
    assert entry['name'] == 'metered'
    assert entry['prefix'] == created['key']['prefix']
    assert entry['tokens'] == 12
    assert entry['tokenQuota'] == 100
    assert entry['tokensUsed'] == 12
    assert entry['remainingQuota'] == 88


# ── 模型目录 ─────────────────────────────────────────────
UPSTREAM_PAYLOAD = {
    'code': 0,
    'data': {
        'models': [
            {'id': 'glm-5.2', 'name': 'GLM 5.2', 'maxInputTokens': 1_000_000, 'maxOutputTokens': 131_072},
            {'id': 'kimi-k3', 'name': 'Kimi K3', 'maxInputTokens': 1_048_576, 'maxOutputTokens': 131_072},
        ],
        'agents': [{'name': 'cli', 'models': ['glm-5.2', 'kimi-k3']}],
    },
}


async def test_models_static_fallback_without_account(api) -> None:
    body = (await api.get('/api/models')).json()
    assert body['source'] == 'static'
    assert body['fetchedAt']
    entry = body['models'][0]
    assert set(entry) == {
        'id', 'displayName', 'contextWindow', 'maxOutput', 'multiplier',
        'capabilities', 'source', 'observedCreditsPerRequest',
    }
    assert entry['source'] == 'static'
    assert entry['multiplier'] is None
    assert entry['capabilities'] == ['chat', 'stream']
    ids = [item['id'] for item in body['models']]
    assert 'glm-5.2' in ids and 'auto' in ids


async def test_models_prefers_upstream(api, seed_account) -> None:
    seed_account(uid='u-gwadmin-models')
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=httpx.Response(200, json=UPSTREAM_PAYLOAD))
        body = (await api.get('/api/models')).json()
    assert body['source'] == 'upstream'
    assert [item['id'] for item in body['models']] == ['glm-5.2', 'kimi-k3']
    first = body['models'][0]
    assert first['displayName'] == 'GLM 5.2'
    assert first['contextWindow'] == 1_000_000
    assert first['maxOutput'] == 131_072
    assert first['source'] == 'upstream'
    assert first['multiplier'] is None


async def test_models_cached_until_refresh(api, seed_account) -> None:
    seed_account(uid='u-gwadmin-cache')
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(CN_MODELS).mock(return_value=httpx.Response(200, json=UPSTREAM_PAYLOAD))
        first = (await api.get('/api/models')).json()
        second = (await api.get('/api/models')).json()
        assert len(route.calls) == 1
        assert second['source'] == 'cache'
        assert [item['id'] for item in second['models']] == [item['id'] for item in first['models']]
        await api.get('/api/models', params={'refresh': 'true'})
        assert len(route.calls) == 2


async def test_models_falls_back_to_static_on_probe_error(api, seed_account) -> None:
    seed_account(uid='u-gwadmin-fallback')
    with respx.mock(assert_all_called=False) as mock:
        mock.get(CN_MODELS).mock(return_value=json_error(404, {'code': 404}))
        mock.get(CN_V3).mock(return_value=json_error(500, {'code': 500}))
        body = (await api.get('/api/models')).json()
    assert body['source'] == 'static'
    assert all(item['source'] == 'static' for item in body['models'])


async def test_models_reports_observed_credits_without_inventing_multiplier(api, runtime) -> None:
    created = await create_key(api, name='meter')
    seed_usage(runtime, day=today_str(), key_id=created['key']['id'], model='glm-5.2', requests=4, credits=10)
    body = (await api.get('/api/models')).json()
    glm = next(item for item in body['models'] if item['id'] == 'glm-5.2')
    assert glm['multiplier'] is None
    assert glm['observedCreditsPerRequest'] == 2.5
    other = next(item for item in body['models'] if item['id'] == 'kimi-k3')
    assert other['observedCreditsPerRequest'] is None


async def test_models_refresh_param_validation(api) -> None:
    assert (await api.get('/api/models', params={'refresh': 'maybe'})).status_code == 422
    assert (await api.get('/api/models', params={'refresh': '0'})).status_code == 200


# ── 测试台 ───────────────────────────────────────────────
async def test_playground_stream_passthrough_without_key(api, runtime, seed_account) -> None:
    seed_account(uid='u-playground-1', access_token='tok-pg')
    chunks = [delta_frame('你好'), delta_frame('，世界'), delta_frame('', finish_reason='stop'), DONE]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await api.post('/api/playground/chat', json={**CHAT_BODY, 'stream': True})
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert response.content == b''.join(chunks)  # 真透传，不是回放
    assert json.loads(route.calls[0].request.content)['stream'] is True
    # 测试台不建密钥、不扣配额
    assert runtime.db.scalar('SELECT COUNT(*) FROM api_keys') == 0
    assert runtime.gateway.metrics.snapshot()['requests'] >= 1


async def test_playground_non_stream_aggregates(api, seed_account) -> None:
    seed_account(uid='u-playground-2')
    chunks = [delta_frame('Hello'), delta_frame(', world'), delta_frame('', finish_reason='stop'), usage_frame(), DONE]
    with respx.mock(assert_all_called=False) as mock:
        mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        response = await api.post('/api/playground/chat', json=CHAT_BODY)
    assert response.status_code == 200
    body = response.json()
    assert body['object'] == 'chat.completion'
    assert body['choices'][0]['message']['content'] == 'Hello, world'
    assert body['usage']['total_tokens'] == 18


async def test_playground_requires_a_request_body(api) -> None:
    response = await api.post('/api/playground/chat', json={'messages': [{'role': 'user', 'content': 'hi'}]})
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'invalid_request'


async def test_playground_without_account_returns_protocol_error(api) -> None:
    response = await api.post('/api/playground/chat', json=CHAT_BODY)
    assert response.status_code == 503
    body = response.json()
    assert body['error']['code'] == 'no_account_available'
    assert 'type' in body['error']  # OpenAI 原生错误体


# ── 集成入口 ─────────────────────────────────────────────
async def test_install_mounts_router_and_guards_admin(settings, runtime) -> None:
    application = FastAPI()
    install_exception_handlers(application)
    application.state.runtime = runtime
    gateway_admin.install(application, runtime)

    async with async_client(application, host='127.0.0.1') as loopback:
        assert (await loopback.get('/api/keys')).status_code == 200
        assert (await loopback.get('/api/stats/overview')).status_code == 200

    async with async_client(application, host='10.9.9.9') as remote:
        response = await remote.get('/api/keys')
        assert response.status_code == 401
        assert response.json()['error']['code'] == 'unauthorized'


async def test_module_router_uses_app_state_runtime(runtime) -> None:
    """不传 runtime 时，模块级 `router` 靠 `app.state.runtime` 工作（与其它 /api 模块一致）。"""
    application = FastAPI()
    install_exception_handlers(application)
    application.state.runtime = runtime
    application.include_router(gateway_admin.router, prefix='/api')

    async with async_client(application) as client:
        created = await client.post('/api/keys', json={'name': 'state-runtime'})
        assert created.status_code == 201
        assert (await client.get('/api/keys')).json()['keys'][0]['name'] == 'state-runtime'


# ── PATCH /api/keys/{id} ─────────────────────────────────
def future_iso(days: int = 5) -> str:
    return (datetime.now().astimezone() + timedelta(days=days)).isoformat()


async def test_patch_key_updates_all_writable_fields(api, runtime) -> None:
    created = await create_key(api, name='before')
    key_id = created['key']['id']
    payload = {
        'name': 'after',
        'expiresAt': future_iso(),
        'maxIps': 4,
        'ipAllowlist': ['10.0.0.5/24', '127.0.0.1'],
        'modelAllowlist': ['glm-5.2', 'kimi-k3'],
        'tokenQuota': 900,
        'variantLimit': 'ai',
        'disabled': True,
    }
    response = await api.patch(f'/api/keys/{key_id}', json=payload)
    assert response.status_code == 200, response.text
    view = response.json()
    assert view['id'] == key_id
    assert view['name'] == 'after'
    assert view['maxIps'] == 4
    assert view['ipAllowlist'] == ['10.0.0.0/24', '127.0.0.1']
    assert view['modelAllowlist'] == ['glm-5.2', 'kimi-k3']
    assert view['tokenQuota'] == 900
    assert view['remainingQuota'] == 900
    assert view['variantLimit'] == 'ai'
    assert view['disabled'] is True

    row = runtime.db.query_one('SELECT * FROM api_keys WHERE id = ?', (key_id,))
    assert row['name'] == 'after'
    assert row['variant_limit'] == 'ai'
    assert row['token_quota'] == 900
    assert row['max_ips'] == 4
    assert int(row['disabled']) == 1
    assert json.loads(row['ip_allowlist_json']) == ['10.0.0.0/24', '127.0.0.1']


async def test_patch_key_clears_optional_fields_with_null_or_empty_list(api) -> None:
    created = await create_key(
        api,
        maxIps=3,
        ipAllowlist=['10.0.0.0/8'],
        modelAllowlist=['glm-5.2'],
        tokenQuota=10,
        expiresAt=future_iso(),
    )
    key_id = created['key']['id']
    cleared = await api.patch(
        f'/api/keys/{key_id}',
        json={
            'maxIps': None,
            'ipAllowlist': [],
            'modelAllowlist': None,
            'tokenQuota': None,
            'expiresAt': None,
            'variantLimit': None,
        },
    )
    assert cleared.status_code == 200
    view = cleared.json()
    assert view['maxIps'] is None
    assert view['ipAllowlist'] == []
    assert view['modelAllowlist'] == []
    assert view['tokenQuota'] is None
    assert view['remainingQuota'] is None
    assert view['expiresAt'] is None
    assert view['variantLimit'] is None


async def test_patch_key_disable_blocks_gateway_immediately_then_recovers(api, runtime) -> None:
    created = await create_key(api, name='toggle')
    key_id, secret = created['key']['id'], created['secret']
    assert runtime.gateway.keys.authenticate(raw_key=secret).key_id == key_id

    disabled = await api.patch(f'/api/keys/{key_id}', json={'disabled': True})
    assert disabled.status_code == 200
    assert disabled.json()['disabled'] is True
    with pytest.raises(gateway_errors.GatewayError) as caught:
        runtime.gateway.keys.authenticate(raw_key=secret)
    assert caught.value.status_code == 401
    assert caught.value.code == 'invalid_api_key'

    enabled = await api.patch(f'/api/keys/{key_id}', json={'disabled': False})
    assert enabled.json()['disabled'] is False
    assert runtime.gateway.keys.authenticate(raw_key=secret).key_id == key_id


async def test_patch_key_rejects_secret_material_without_echoing_it(api) -> None:
    created = await create_key(api, name='no-secrets')
    key_id, secret = created['key']['id'], created['secret']
    digest = hashlib.sha256(secret.encode('utf-8')).hexdigest()
    for field, value in (
        ('key_hash', digest),
        ('keyHash', digest),
        ('hash', digest),
        ('secret', secret),
        ('key', secret),
    ):
        response = await api.patch(f'/api/keys/{key_id}', json={field: value})
        assert response.status_code == 422, field
        assert response.json()['error']['details']['field'] == field
        # 错误体不能把用户传进来的明文/摘要回显出去
        assert digest not in response.text
        assert secret not in response.text


async def test_patch_key_rejects_unknown_field(api) -> None:
    created = await create_key(api)
    response = await api.patch(f'/api/keys/{created["key"]["id"]}', json={'nope': 1})
    assert response.status_code == 422
    assert response.json()['error']['details']['field'] == 'nope'


async def test_patch_key_rejects_invalid_values(api) -> None:
    created = await create_key(api)
    key_id = created['key']['id']
    for payload in (
        {'ipAllowlist': ['not-an-ip']},
        {'variantLimit': 'xx'},
        {'expiresAt': iso_days_ago(1)},
        {'tokenQuota': 0},
        {'maxIps': 0},
        {'maxIps': 'lots'},
        {'disabled': 'yes'},
        {'disabled': 1},
        {'modelAllowlist': 'glm-5.2'},
        {'name': ''},
    ):
        response = await api.patch(f'/api/keys/{key_id}', json=payload)
        assert response.status_code == 422, payload


async def test_patch_key_ignores_readonly_display_fields(api, runtime) -> None:
    """前端把 GET 的 KeyView 整个回传时应能更新，只读字段被忽略而不是报错。"""
    created = await create_key(api, name='ro')
    key_id = created['key']['id']
    with runtime.db.write() as conn:
        conn.execute('UPDATE api_keys SET tokens_used = 12 WHERE id = ?', (key_id,))
    view = (await api.get(f'/api/keys/{key_id}')).json()
    view['name'] = 'ro-2'
    response = await api.patch(f'/api/keys/{key_id}', json=view)
    assert response.status_code == 200, response.text
    assert response.json()['name'] == 'ro-2'
    assert response.json()['tokensUsed'] == 12


async def test_patch_key_empty_body_422(api) -> None:
    created = await create_key(api)
    response = await api.patch(f'/api/keys/{created["key"]["id"]}', json={})
    assert response.status_code == 422
    assert 'fields' in response.json()['error']['details']


async def test_patch_unknown_key_404(api) -> None:
    response = await api.patch('/api/keys/key_missing', json={'name': 'x'})
    assert response.status_code == 404
    assert response.json()['error']['code'] == 'key_not_found'


async def test_patch_key_is_audited_without_secrets(api, runtime) -> None:
    created = await create_key(api, name='audited-patch')
    key_id = created['key']['id']
    await api.patch(f'/api/keys/{key_id}', json={'name': 'n2', 'disabled': True})
    row = runtime.db.query_one(
        "SELECT * FROM audit_logs WHERE action = 'key.update' ORDER BY id DESC"
    )
    detail = json.loads(row['detail_json'])
    assert detail['fields'] == ['name', 'disabled']
    dumped = json.dumps(dict(row), default=str)
    assert created['secret'] not in dumped
    assert hashlib.sha256(created['secret'].encode('utf-8')).hexdigest() not in dumped


# ── GET /api/keys/{id}/usage ─────────────────────────────
async def test_key_usage_empty_returns_zero_filled_days(api) -> None:
    created = await create_key(api, name='empty-usage')
    body = (await api.get(f'/api/keys/{created["key"]["id"]}/usage', params={'days': 7})).json()
    assert body['key']['id'] == created['key']['id']
    assert body['key']['name'] == 'empty-usage'
    assert body['days'] == 7
    assert len(body['daily']) == 7
    assert body['daily'][-1]['day'] == today_str()
    assert body['from'] == day_str(6) and body['to'] == today_str()
    assert all(item['requests'] == 0 and item['tokens'] == 0 for item in body['daily'])
    assert body['totals'] == {'requests': 0, 'tokensIn': 0, 'tokensOut': 0, 'credits': 0, 'tokens': 0}
    assert body['lifetime'] == body['totals']
    assert body['ips'] == []
    assert body['topModels'] == []


async def test_key_usage_window_totals_and_lifetime(api, runtime) -> None:
    created = await create_key(api, name='window')
    key_id = created['key']['id']
    seed_usage(
        runtime, day=today_str(), key_id=key_id, model='glm-5.2',
        requests=2, tokens_in=3, tokens_out=4, credits=5,
    )
    seed_usage(
        runtime, day=day_str(2), key_id=key_id, model='glm-5.2',
        requests=1, tokens_in=1, tokens_out=2, credits=1,
    )
    seed_usage(
        runtime, day=day_str(20), key_id=key_id, model='kimi-k3',
        requests=10, tokens_in=20, tokens_out=30, credits=40,
    )

    body = (await api.get(f'/api/keys/{key_id}/usage', params={'days': 7})).json()
    assert body['totals'] == {'requests': 3, 'tokensIn': 4, 'tokensOut': 6, 'credits': 6, 'tokens': 10}
    assert body['lifetime'] == {
        'requests': 13,
        'tokensIn': 24,
        'tokensOut': 36,
        'credits': 46,
        'tokens': 60,
    }
    by_day = {item['day']: item for item in body['daily']}
    assert by_day[today_str()]['requests'] == 2
    assert by_day[day_str(2)]['requests'] == 1
    assert by_day[day_str(1)]['requests'] == 0
    assert day_str(20) not in by_day  # 窗口外


async def test_key_usage_top_models_sorted_with_share(api, runtime) -> None:
    created = await create_key(api, name='models')
    key_id = created['key']['id']
    seed_usage(
        runtime, day=today_str(), key_id=key_id, model='glm-5.2',
        requests=3, tokens_in=6, tokens_out=9, credits=3,
    )
    seed_usage(
        runtime, day=today_str(), key_id=key_id, model='kimi-k3',
        requests=1, tokens_in=1, tokens_out=1, credits=1,
    )
    body = (await api.get(f'/api/keys/{key_id}/usage')).json()
    assert [item['model'] for item in body['topModels']] == ['glm-5.2', 'kimi-k3']
    assert body['topModels'][0]['tokens'] == 15
    assert body['topModels'][0]['share'] == 0.75
    assert body['topModels'][1]['share'] == 0.25


async def test_key_usage_ips_newest_first_and_capped(api, runtime) -> None:
    created = await create_key(api, name='ips')
    key_id = created['key']['id']
    base = datetime.now().astimezone()
    for index in range(105):
        stamp = (base - timedelta(minutes=index)).isoformat(timespec='seconds')
        seed_ip(runtime, key_id=key_id, ip=f'10.9.0.{index}', first_seen=stamp, last_seen=stamp)
    body = (await api.get(f'/api/keys/{key_id}/usage')).json()
    assert len(body['ips']) == 100
    assert body['ips'][0]['ip'] == '10.9.0.0'  # last_seen 最新
    assert body['key']['ipCount'] == 105
    assert set(body['ips'][0]) == {'ip', 'firstSeen', 'lastSeen'}
    stamps = [item['lastSeen'] for item in body['ips']]
    assert stamps == sorted(stamps, reverse=True)


async def test_key_usage_hides_secret_and_hash(api, runtime) -> None:
    created = await create_key(api, name='privacy')
    key_id, secret = created['key']['id'], created['secret']
    seed_ip(runtime, key_id=key_id, ip='127.0.0.1')
    response = await api.get(f'/api/keys/{key_id}/usage')
    assert response.status_code == 200
    assert secret not in response.text
    assert hashlib.sha256(secret.encode('utf-8')).hexdigest() not in response.text
    assert 'key_hash' not in response.text and 'keyHash' not in response.text


async def test_key_usage_isolates_other_keys(api, runtime) -> None:
    mine = await create_key(api, name='mine')
    other = await create_key(api, name='other')
    seed_usage(runtime, day=today_str(), key_id=mine['key']['id'], model='glm-5.2', requests=2, credits=2)
    seed_usage(runtime, day=today_str(), key_id=other['key']['id'], model='glm-5.2', requests=99, credits=99)
    body = (await api.get(f'/api/keys/{mine["key"]["id"]}/usage')).json()
    assert body['totals']['requests'] == 2
    assert body['lifetime']['credits'] == 2


async def test_key_usage_reflects_limits_and_quota(api) -> None:
    created = await create_key(api, name='limited')
    key_id = created['key']['id']
    await api.patch(f'/api/keys/{key_id}', json={'tokenQuota': 1000, 'maxIps': 5, 'disabled': True})
    body = (await api.get(f'/api/keys/{key_id}/usage')).json()
    assert body['key']['tokenQuota'] == 1000
    assert body['key']['maxIps'] == 5
    assert body['key']['disabled'] is True
    assert body['key']['ipCount'] == 0


async def test_key_usage_bounds_and_404(api) -> None:
    created = await create_key(api)
    key_id = created['key']['id']
    assert (await api.get(f'/api/keys/{key_id}/usage', params={'days': 0})).status_code == 422
    assert (await api.get(f'/api/keys/{key_id}/usage', params={'days': 91})).status_code == 422
    assert (await api.get(f'/api/keys/{key_id}/usage', params={'days': 90})).status_code == 200
    missing = await api.get('/api/keys/key_missing/usage')
    assert missing.status_code == 404
    assert missing.json()['error']['code'] == 'key_not_found'
