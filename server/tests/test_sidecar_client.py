"""sidecar HTTP 客户端：错误映射、超时、端点形状（全部 respx，不联网）。"""
from __future__ import annotations

import json

import httpx
import pytest
import respx

from ofa.sidecar.client import SidecarClient, SidecarError

BASE = 'http://127.0.0.1:7871'


def client(settings) -> SidecarClient:
    return SidecarClient(settings)


async def test_health_ok(settings) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/health').mock(
            return_value=httpx.Response(200, json={'ok': True, 'coreVersion': '0.1.57'})
        )
        payload = await client(settings).health()
    assert payload['ok'] is True
    assert payload['coreVersion'] == '0.1.57'


async def test_clients_passthrough(settings) -> None:
    body = {'clients': [{'target': 'workbuddy', 'installed': True}], 'probedAt': '2026-11-26T00:00:00+08:00'}
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/clients').mock(return_value=httpx.Response(200, json=body))
        payload = await client(settings).clients()
    assert payload == body


async def test_connect_error_maps_to_sidecar_unavailable(settings) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/health').mock(side_effect=httpx.ConnectError('refused'))
        with pytest.raises(SidecarError) as caught:
            await client(settings).health()
    assert caught.value.code == 'sidecar_unavailable'
    assert caught.value.http_status == 503


async def test_timeout_maps_to_sidecar_unavailable(settings) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/clients').mock(side_effect=httpx.ReadTimeout('slow'))
        with pytest.raises(SidecarError) as caught:
            await client(settings).clients()
    assert caught.value.code == 'sidecar_unavailable'


async def test_409_maps_to_switch_in_progress_with_details(settings) -> None:
    error = {
        'error': {
            'code': 'switch_in_progress',
            'message': '已有切换任务在执行，请等待其结束后重试',
            'details': {'jobId': 'job_current'},
        }
    }
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f'{BASE}/switch').mock(return_value=httpx.Response(409, json=error))
        with pytest.raises(SidecarError) as caught:
            await client(settings).start_switch({'target': 'all', 'account': {}})
    assert caught.value.code == 'switch_in_progress'
    assert caught.value.http_status == 409
    assert caught.value.details == {'jobId': 'job_current'}


async def test_400_maps_to_invalid_request_422(settings) -> None:
    error = {'error': {'code': 'invalid_request', 'message': '未知 target', 'details': {}}}
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f'{BASE}/switch').mock(return_value=httpx.Response(400, json=error))
        with pytest.raises(SidecarError) as caught:
            await client(settings).start_switch({'target': 'xx', 'account': {}})
    assert caught.value.code == 'invalid_request'
    assert caught.value.http_status == 422


async def test_not_supported_maps_to_501(settings) -> None:
    error = {'error': {'code': 'not_supported', 'message': '仅 Windows', 'details': {}}}
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f'{BASE}/switch').mock(return_value=httpx.Response(400, json=error))
        with pytest.raises(SidecarError) as caught:
            await client(settings).start_switch({'target': 'ide', 'account': {}})
    assert caught.value.code == 'not_supported'
    assert caught.value.http_status == 501


async def test_job_not_found_maps_to_404(settings) -> None:
    error = {'error': {'code': 'job_not_found', 'message': '任务不存在', 'details': {}}}
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/jobs/job_x').mock(return_value=httpx.Response(404, json=error))
        with pytest.raises(SidecarError) as caught:
            await client(settings).job('job_x')
    assert caught.value.code == 'job_not_found'
    assert caught.value.http_status == 404


async def test_500_maps_to_sidecar_error(settings) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/clients').mock(
            return_value=httpx.Response(500, json={'error': {'code': 'internal_error', 'message': 'boom'}})
        )
        with pytest.raises(SidecarError) as caught:
            await client(settings).clients()
    assert caught.value.http_status == 502
    assert caught.value.code == 'internal_error'


async def test_switch_requires_job_id(settings) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f'{BASE}/switch').mock(return_value=httpx.Response(202, json={}))
        with pytest.raises(SidecarError) as caught:
            await client(settings).start_switch({'target': 'all', 'account': {}})
    assert caught.value.code == 'sidecar_error'


async def test_sessions_list_passes_query_params(settings) -> None:
    body = {
        'sessions': [{'id': 's1', 'title': 't', 'updatedAt': 1, 'messageCount': 2, 'bytes': 3, 'workspace': 'w'}],
        'source': {'client': 'workbuddy', 'accountId': 'acc_1', 'uid': 'u-1', 'variant': 'cn', 'roots': []},
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f'{BASE}/sessions').mock(return_value=httpx.Response(200, json=body))
        listed = await client(settings).sessions(
            {'client': 'workbuddy', 'accountId': 'acc_1', 'uid': 'u-1', 'variant': 'cn', 'roots': 'D:/tmp/a'}
        )
    assert listed == body
    query = dict(route.calls.last.request.url.params)
    assert query == {
        'client': 'workbuddy',
        'accountId': 'acc_1',
        'uid': 'u-1',
        'variant': 'cn',
        'roots': 'D:/tmp/a',
    }


async def test_session_detail_path_and_query(settings) -> None:
    body = {'id': 's1', 'title': 't', 'firstUserMessage': 'hi', 'source': {'client': 'ide'}}
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f'{BASE}/sessions/ide/s1').mock(return_value=httpx.Response(200, json=body))
        detail = await client(settings).session_detail('ide', 's1', {'accountId': 'acc_1', 'uid': 'u-1'})
    assert detail == body
    assert dict(route.calls.last.request.url.params) == {'accountId': 'acc_1', 'uid': 'u-1'}


async def test_copy_sessions_returns_job_id(settings) -> None:
    payload = {
        'client': 'workbuddy',
        'fromAccountId': 'acc_1',
        'toAccountId': 'acc_2',
        'sessionIds': ['s1'],
        'options': {'restart': False},
        'fromAccount': {'uid': 'u-1', 'variant': 'cn'},
        'toAccount': {'uid': 'u-2', 'variant': 'cn'},
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(f'{BASE}/sessions/copy').mock(
            return_value=httpx.Response(202, json={'jobId': 'job_copy_1'})
        )
        job_id = await client(settings).copy_sessions(payload)
    assert job_id == 'job_copy_1'
    sent = json.loads(route.calls.last.request.content)
    assert sent == payload


async def test_copy_in_progress_maps_to_409(settings) -> None:
    error = {
        'error': {
            'code': 'session_copy_in_progress',
            'message': '已有客户端变更任务在执行',
            'details': {'jobId': 'job_x'},
        }
    }
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f'{BASE}/sessions/copy').mock(return_value=httpx.Response(409, json=error))
        with pytest.raises(SidecarError) as caught:
            await client(settings).copy_sessions({'client': 'workbuddy'})
    assert caught.value.code == 'session_copy_in_progress'
    assert caught.value.http_status == 409


async def test_session_not_found_maps_to_404(settings) -> None:
    error = {'error': {'code': 'session_not_found', 'message': '会话不存在', 'details': {}}}
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f'{BASE}/sessions/workbuddy/s1').mock(return_value=httpx.Response(404, json=error))
        with pytest.raises(SidecarError) as caught:
            await client(settings).session_detail('workbuddy', 's1', {})
    assert caught.value.code == 'session_not_found'
    assert caught.value.http_status == 404


async def test_local_client_ignores_socks_proxy_env(settings, monkeypatch) -> None:
    """用户开了 SOCKS 代理但没装 socksio 时，构造 sidecar 客户端不能 ImportError。"""
    monkeypatch.setenv('ALL_PROXY', 'socks5://127.0.0.1:9')
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    local = SidecarClient(settings)
    assert local.client.trust_env is False
    await local.aclose()
