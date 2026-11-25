"""管理面 × 网关的集成测试：真实 `create_app` + 真实 DB + respx 拦上游。

与 `test_api_gateway_admin.py` 的分工：

- 那个文件把 `build_router` 挂在临时 app 上，只验证管理面的**契约与校验**；
- 本文件用 `create_app(Settings(data_dir=tmp))` 起**完整应用**（含 `/v1` 三协议与
  `gateway/logstore` 写侧），验证「建密钥 → 真实转发 → 记账 → 管理面读回」的闭环，
  以及「管理面改限额 → 网关下一次请求立刻生效」的反向闭环。

约定：
- 上游一律 respx 拦截 `CN_CHAT`，不联网；未 mock 的上游调用会直接报错（respx 默认
  `assert_all_mocked`），这本身就是「不该发请求」的断言。
- 夹具注入 `Runtime` 但保留真实 lifespan（`app.state.runtime`、脱敏安装照常），
  只是不启动调度器（避免 09:00 签到任务偶发触发）。
- 客户端固定 `client=('127.0.0.1', 51234)`，等价于「管理员在本机」。
"""
from __future__ import annotations

import asyncio
from collections import namedtuple
from contextlib import contextmanager

import pytest
import respx
from starlette.testclient import TestClient

from gateway_helpers import CN_CHAT, DONE, delta_frame, sse_response, usage_frame
from ofa.config import PACKAGE_ROOT, Settings
from ofa.main import create_app
from ofa.runtime import Runtime

Live = namedtuple('Live', 'client runtime app')

MODEL = 'glm-5.2'


# ── 夹具与工具 ───────────────────────────────────────────
@pytest.fixture
def live(tmp_path):
    settings = Settings(
        data_dir=tmp_path / 'data',
        repo_root=tmp_path,
        migrations_dir=PACKAGE_ROOT / 'migrations',
        sidecar_autostart=False,
        switch_poll_sec=0.05,
    )
    runtime = Runtime.create(settings)
    app = create_app(settings, runtime=runtime)
    try:
        with TestClient(app, client=('127.0.0.1', 51234)) as client:
            yield Live(client, runtime, app)
    finally:
        asyncio.run(runtime.aclose())


def seed_account(runtime: Runtime, *, uid: str = 'u-int-0001', variant: str = 'cn') -> dict:
    """往真实账号库塞一个可用账号（绕过扫码），返回账号 DTO。"""
    return runtime.store.upsert_login(
        variant=variant,
        uid=uid,
        nickname='集成',
        enterprise_id='',
        token_expires_at=None,
        secrets={'access_token': f'tok-{uid}', 'refresh_token': '', 'uid': uid},
    )


def new_key(client: TestClient, **overrides) -> dict:
    """走 `POST /api/keys` 建密钥（明文只在此处出现）。"""
    payload = {'name': 'integration', **overrides}
    response = client.post('/api/keys', json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    return {'id': body['key']['id'], 'secret': body['secret'], 'view': body['key']}


def auth(secret: str) -> dict[str, str]:
    return {'Authorization': f'Bearer {secret}'}


def chat(client: TestClient, secret: str, *, model: str = MODEL, stream: bool = False):
    return client.post(
        '/v1/chat/completions',
        headers=auth(secret),
        json={
            'model': model,
            'messages': [{'role': 'user', 'content': 'hi'}],
            'stream': stream,
        },
    )


@contextmanager
def upstream(*, prompt: int = 11, completion: int = 7, text: str = 'hi'):
    """mock 一次上游 chat 流（含 usage 末帧，记账才有数字）。"""
    chunks = [
        delta_frame(text),
        delta_frame('', finish_reason='stop'),
        usage_frame(prompt, completion),
        DONE,
    ]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(CN_CHAT).mock(return_value=sse_response(*chunks))
        yield route


def log_rows(client: TestClient) -> list[dict]:
    return client.get('/api/logs').json()['logs']


# ── 1. 建密钥 → 真实转发 → tokensUsed / 用量台账 ─────────
def test_key_created_via_api_then_chat_updates_usage(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='flow')

    with upstream(prompt=11, completion=7) as route:
        response = chat(live.client, key['secret'])

    assert response.status_code == 200, response.text
    assert response.json()['usage']['total_tokens'] == 18
    assert len(route.calls) == 1

    listing = live.client.get('/api/keys').json()['keys']
    assert len(listing) == 1
    assert listing[0]['tokensUsed'] == 18
    assert listing[0]['remainingQuota'] is None  # 没设配额

    usage = live.client.get(f'/api/keys/{key["id"]}/usage', params={'days': 1}).json()
    assert usage['totals'] == {'requests': 1, 'tokensIn': 11, 'tokensOut': 7, 'credits': 0, 'tokens': 18}
    assert usage['lifetime']['tokens'] == 18
    assert usage['daily'][-1]['requests'] == 1
    assert usage['daily'][-1]['tokens'] == 18
    assert usage['topModels'][0]['model'] == MODEL
    assert usage['topModels'][0]['share'] == 1.0


# ── 2. 同一笔请求：request_logs / usage_* / 管理面读回 ────
def test_single_request_visible_in_logs_and_stats(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='traceable')

    with upstream(prompt=11, completion=7):
        assert chat(live.client, key['secret']).status_code == 200

    rows = log_rows(live.client)
    assert len(rows) == 1
    entry = rows[0]
    assert entry['keyId'] == key['id']
    assert entry['keyName'] == 'traceable'
    assert entry['protocol'] == 'chat'
    assert entry['model'] == MODEL
    assert entry['statusCode'] == 200
    assert entry['promptTokens'] == 11
    assert entry['completionTokens'] == 7
    assert entry['firstTokenMs'] is not None
    assert entry['totalMs'] is not None
    assert entry['errorCode'] == ''

    today = live.client.get('/api/stats/overview').json()['today']
    assert today['requests'] == 1
    assert today['tokensIn'] == 11
    assert today['tokensOut'] == 7
    assert today['tokens'] == 18
    assert today['logRequests'] == 1
    assert today['errors'] == 0
    assert today['errorRate'] == 0.0
    assert today['firstTokenMs']['count'] == 1

    models = live.client.get('/api/stats/models').json()['models']
    assert [(item['model'], item['requests'], item['tokens']) for item in models] == [(MODEL, 1, 18)]


def test_usage_daily_and_hourly_written_and_readable(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client)

    with upstream(prompt=11, completion=7):
        assert chat(live.client, key['secret']).status_code == 200

    daily_rows = live.runtime.db.query('SELECT * FROM usage_daily')
    hourly_rows = live.runtime.db.query('SELECT * FROM usage_hourly')
    assert len(daily_rows) == 1 and len(hourly_rows) == 1
    assert daily_rows[0]['key_id'] == key['id']
    assert daily_rows[0]['model'] == MODEL
    assert daily_rows[0]['requests'] == 1
    assert daily_rows[0]['tokens_in'] == 11
    assert daily_rows[0]['tokens_out'] == 7
    assert len(daily_rows[0]['day']) == 10  # YYYY-MM-DD
    assert len(hourly_rows[0]['hour']) == 13  # YYYY-MM-DDTHH

    daily = live.client.get('/api/stats/daily', params={'days': 1}).json()['days'][-1]
    assert daily['requests'] == 1 and daily['tokens'] == 18
    hourly = live.client.get('/api/stats/hourly', params={'hours': 1}).json()['hours'][-1]
    assert hourly['requests'] == 1 and hourly['tokens'] == 18


# ── 3. 配额：429 → PATCH 提高 → 恢复 ────────────────────
def test_quota_exhausted_then_patch_restores(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='quota', tokenQuota=10)

    with upstream(prompt=11, completion=7):
        first = chat(live.client, key['secret'])
    assert first.status_code == 200
    assert live.client.get('/api/keys').json()['keys'][0]['tokensUsed'] == 18

    blocked = chat(live.client, key['secret'])  # 401/429 在鉴权阶段拦下，不会打上游
    assert blocked.status_code == 429
    assert blocked.json()['error']['code'] == 'insufficient_quota'
    assert blocked.json()['error']['type'] == 'insufficient_quota'

    patched = live.client.patch(f'/api/keys/{key["id"]}', json={'tokenQuota': 1000})
    assert patched.status_code == 200
    assert patched.json()['tokenQuota'] == 1000
    assert patched.json()['tokensUsed'] == 18
    assert patched.json()['remainingQuota'] == 982

    with upstream(prompt=1, completion=1):
        restored = chat(live.client, key['secret'])
    assert restored.status_code == 200
    assert live.client.get('/api/keys').json()['keys'][0]['tokensUsed'] == 20


# ── 4. 停用 / 恢复 ──────────────────────────────────────
def test_disabled_key_is_401_and_patch_enables_again(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='toggle')

    with upstream():
        assert chat(live.client, key['secret']).status_code == 200

    assert live.client.patch(f'/api/keys/{key["id"]}', json={'disabled': True}).status_code == 200
    blocked = chat(live.client, key['secret'])
    assert blocked.status_code == 401
    assert blocked.json()['error']['code'] == 'invalid_api_key'
    assert 'disabled' in blocked.json()['error']['message'].lower()

    assert live.client.patch(f'/api/keys/{key["id"]}', json={'disabled': False}).status_code == 200
    with upstream():
        assert chat(live.client, key['secret']).status_code == 200


# ── 5. 轮换：旧明文 401、新明文 200 ──────────────────────
def test_rotate_invalidates_old_secret_and_accepts_new(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='rotate')

    with upstream(prompt=11, completion=7):
        assert chat(live.client, key['secret']).status_code == 200
    assert live.client.get('/api/keys').json()['keys'][0]['tokensUsed'] == 18

    rotated = live.client.post(f'/api/keys/{key["id"]}/rotate').json()
    new_secret = rotated['secret']
    assert new_secret != key['secret']

    old = chat(live.client, key['secret'])
    assert old.status_code == 401
    assert old.json()['error']['code'] == 'invalid_api_key'

    with upstream(prompt=1, completion=1):
        fresh = chat(live.client, new_secret)
    assert fresh.status_code == 200
    # 轮换不重置配额计数（同一把 key 的用量连续）
    assert live.client.get('/api/keys').json()['keys'][0]['tokensUsed'] == 20


# ── 6. IP 白名单：本机不在名单 → 403，加进去 → 200 ───────
def test_ip_allowlist_blocks_loopback_until_patched(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='ip', ipAllowlist=['10.0.0.0/24'])

    blocked = chat(live.client, key['secret'])
    assert blocked.status_code == 403
    assert blocked.json()['error']['code'] == 'ip_not_allowed'

    patched = live.client.patch(
        f'/api/keys/{key["id"]}', json={'ipAllowlist': ['10.0.0.0/24', '127.0.0.1']}
    )
    assert patched.status_code == 200
    assert patched.json()['ipAllowlist'] == ['10.0.0.0/24', '127.0.0.1']

    with upstream():
        allowed = chat(live.client, key['secret'])
    assert allowed.status_code == 200
    assert live.client.get(f'/api/keys/{key["id"]}/usage').json()['ips'][0]['ip'] == '127.0.0.1'


# ── 7. 模型白名单 ───────────────────────────────────────
def test_model_allowlist_rejects_other_model_then_allows_listed(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='models', modelAllowlist=['kimi-k3'])

    blocked = chat(live.client, key['secret'], model=MODEL)
    assert blocked.status_code == 403
    assert blocked.json()['error']['code'] == 'model_not_allowed'

    with upstream(prompt=3, completion=1):
        allowed = chat(live.client, key['secret'], model='kimi-k3')
    assert allowed.status_code == 200

    rows = log_rows(live.client)
    assert len(rows) == 1  # 403 在 handler 早期拦下，不产生流水（见报告「已知缺口」）
    assert rows[0]['model'] == 'kimi-k3'


# ── 8. 三协议各一笔：protocol 字段与统计 ────────────────
def test_three_protocols_are_logged_with_protocol_field(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='protocols')
    headers = auth(key['secret'])

    with upstream(prompt=11, completion=7):
        assert chat(live.client, key['secret']).status_code == 200
    with upstream(prompt=3, completion=1):
        responses = live.client.post(
            '/v1/responses', headers=headers, json={'model': MODEL, 'input': 'hi'}
        )
    with upstream(prompt=2, completion=5):
        messages = live.client.post(
            '/v1/messages',
            headers=headers,
            json={'model': MODEL, 'max_tokens': 64, 'messages': [{'role': 'user', 'content': 'hi'}]},
        )
    assert responses.status_code == 200, responses.text
    assert messages.status_code == 200, messages.text

    rows = log_rows(live.client)
    assert sorted(row['protocol'] for row in rows) == ['chat', 'messages', 'responses']
    assert all(row['keyId'] == key['id'] and row['statusCode'] == 200 for row in rows)

    today = live.client.get('/api/stats/overview').json()['today']
    assert today['requests'] == 3
    assert today['tokensIn'] == 11 + 3 + 2
    assert today['tokensOut'] == 7 + 1 + 5
    assert today['tokens'] == 29

    models = live.client.get('/api/stats/models').json()['models']
    assert [(item['model'], item['requests'], item['tokens']) for item in models] == [(MODEL, 3, 29)]


# ── 9. 测试台：不建 key、不计配额、但按管理员身份落账 ────
def test_playground_creates_no_key_and_counts_no_quota(live: Live) -> None:
    seed_account(live.runtime)
    assert live.client.get('/api/keys').json()['keys'] == []

    with upstream(prompt=11, completion=7):
        response = live.client.post(
            '/api/playground/chat',
            json={'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]},
        )
    assert response.status_code == 200, response.text
    assert response.json()['choices'][0]['message']['content'] == 'hi'

    assert live.client.get('/api/keys').json()['keys'] == []  # 不建密钥
    assert live.runtime.db.scalar('SELECT COUNT(*) FROM api_keys') == 0

    rows = log_rows(live.client)
    assert len(rows) == 1
    assert rows[0]['keyId'] is None  # 管理员请求不伪造 key_id
    assert rows[0]['keyName'] is None

    # 用量记在「无密钥」桶里，管理端统计能看见但不属于任何 key
    orphan = live.runtime.db.query_one("SELECT * FROM usage_daily WHERE key_id = ''")
    assert orphan is not None
    assert orphan['requests'] == 1 and orphan['tokens_in'] == 11
    keys_stats = live.client.get('/api/stats/keys').json()['keys']
    assert [item['keyId'] for item in keys_stats] == [None]
    assert keys_stats[0]['requests'] == 1


# ── 10. 非 loopback：管理接口一律 401 ───────────────────
def test_admin_endpoints_reject_non_loopback(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='remote-guard')

    remote = TestClient(live.app, client=('10.1.2.3', 123))
    try:
        for path in ('/api/keys', '/api/logs', '/api/stats/overview', '/api/models'):
            response = remote.get(path)
            assert response.status_code == 401, path
            assert response.json()['error']['code'] == 'unauthorized'

        playground = remote.post(
            '/api/playground/chat',
            json={'model': MODEL, 'messages': [{'role': 'user', 'content': 'hi'}]},
        )
        assert playground.status_code == 401
        patch = remote.patch(f'/api/keys/{key["id"]}', json={'disabled': True})
        assert patch.status_code == 401
        # 被拒的管理调用不能改动数据
        assert live.client.get('/api/keys').json()['keys'][0]['disabled'] is False
    finally:
        remote.close()


# ── 11. 流式请求同样记账（首字/总耗时）────────────────────
def test_streaming_chat_records_first_token_and_total_ms(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='stream')

    with upstream(prompt=11, completion=7):
        response = chat(live.client, key['secret'], stream=True)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert 'data: [DONE]' in response.text

    entry = log_rows(live.client)[0]
    assert entry['statusCode'] == 200
    assert isinstance(entry['firstTokenMs'], int)
    assert isinstance(entry['totalMs'], int)
    assert entry['totalMs'] >= entry['firstTokenMs']
    today = live.client.get('/api/stats/overview').json()['today']
    assert today['requests'] == 1 and today['errors'] == 0


# ── 12. 上游失败：503 落流水 + 统计错误率 ────────────────
def test_upstream_failure_is_logged_and_counted_as_error(live: Live) -> None:
    key = new_key(live.client, name='failing')  # 不塞账号 → 上游不可达

    response = chat(live.client, key['secret'])
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'no_account_available'

    entry = log_rows(live.client)[0]
    assert entry['statusCode'] == 503
    assert entry['errorCode'] == 'no_account_available'
    assert entry['accountId'] is None
    assert entry['promptTokens'] == 0

    today = live.client.get('/api/stats/overview').json()['today']
    assert today['requests'] == 1
    assert today['logRequests'] == 1
    assert today['errors'] == 1
    assert today['errorRate'] == 1.0
    filtered = live.client.get('/api/logs', params={'status': '5xx'}).json()['logs']
    assert len(filtered) == 1


# ── 13. 统计口径与日志条数一致（多次请求）────────────────
def test_stats_agree_with_logs_across_requests(live: Live) -> None:
    seed_account(live.runtime)
    key = new_key(live.client, name='consistency')

    for prompt, completion in ((11, 7), (3, 1)):
        with upstream(prompt=prompt, completion=completion):
            assert chat(live.client, key['secret']).status_code == 200

    rows = log_rows(live.client)
    assert len(rows) == 2
    today = live.client.get('/api/stats/overview').json()['today']
    assert today['logRequests'] == len(rows)
    assert today['tokens'] == sum((row['promptTokens'] or 0) + (row['completionTokens'] or 0) for row in rows)

    usage = live.client.get(f'/api/keys/{key["id"]}/usage', params={'days': 1}).json()
    assert usage['totals']['requests'] == len(rows)
    assert usage['totals']['tokens'] == today['tokens']


# ── 14. 已知缺口：密钥鉴权类失败（401/403/429）不落流水 ───
def test_auth_failures_are_not_logged_yet(live: Live) -> None:
    """**已知缺口**（本片只记录、不修）：鉴权/白名单/配额在 `require_api_key` 与
    handler 早期被拦下，还没走到 `relay.finish()`，因此不写 `request_logs`。

    影响：管理端日志页看不到「被拒绝的请求」，错误率只覆盖进入 relay 的请求
    （503/502/上游 4xx）。修法在 `gateway/auth.py` 或 `gateway/chat.py`（他人所有权），
    本片不动；等写侧补上后把本用例改成断言 4 条。
    """
    seed_account(live.runtime)
    key = new_key(live.client, name='denied')

    with upstream():
        assert chat(live.client, key['secret']).status_code == 200
    assert len(log_rows(live.client)) == 1

    live.client.patch(f'/api/keys/{key["id"]}', json={'disabled': True})
    assert chat(live.client, key['secret']).status_code == 401
    live.client.patch(f'/api/keys/{key["id"]}', json={'disabled': False, 'ipAllowlist': ['10.0.0.0/24']})
    assert chat(live.client, key['secret']).status_code == 403

    assert len(log_rows(live.client)) == 1  # 401 / 403 都没留下流水
    today = live.client.get('/api/stats/overview').json()['today']
    assert today['logRequests'] == 1
    assert today['errors'] == 0


# ── 15. 两套凭据分离：网关密钥不能当管理员 token 用 ──────
def test_gateway_key_cannot_call_admin_api(tmp_path) -> None:
    """`OFA_ADMIN_TOKEN` 已设置时：`/api/*` 只认管理 token，网关密钥只在 `/v1/*` 有效。"""
    admin_token = 'admin-token-for-test'
    settings = Settings(
        data_dir=tmp_path / 'data',
        repo_root=tmp_path,
        migrations_dir=PACKAGE_ROOT / 'migrations',
        admin_token=admin_token,
        sidecar_autostart=False,
        switch_poll_sec=0.05,
    )
    runtime = Runtime.create(settings)
    app = create_app(settings, runtime=runtime)
    try:
        with TestClient(app, client=('127.0.0.1', 51234)) as client:
            seed_account(runtime)
            created = client.post('/api/keys', headers=auth(admin_token), json={'name': 'separated'})
            assert created.status_code == 201, created.text
            secret = created.json()['secret']

            assert client.get('/api/keys').status_code == 401  # 没带管理 token
            assert client.get('/api/keys', headers=auth(secret)).status_code == 401  # 网关 key 不行
            with upstream():
                assert chat(client, secret).status_code == 200  # /v1 反而只认它
    finally:
        asyncio.run(runtime.aclose())
