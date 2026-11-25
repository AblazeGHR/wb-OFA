"""M2 路由 smoke：main 上必须真的存在切号/探测/会话链路（web 联调曾报 404）。"""
from __future__ import annotations

import httpx
import respx

from ofa.main import create_app
from tests.test_api_switch import SIDECAR, sidecar_up

EXPECTED_M2_PATHS = {
    '/api/clients',
    '/api/switch',
    '/api/sessions',
    '/api/sessions/copy',
    '/api/session-links',
    '/api/session-links/{link_id}',
    '/api/session-links/{link_id}/sync',
}


def test_m2_routes_are_registered_in_app(settings) -> None:
    app = create_app(settings)
    paths = set(app.openapi()['paths'])
    assert EXPECTED_M2_PATHS <= paths


async def test_clients_route_is_served_by_main_app(client) -> None:
    payload = {'clients': [], 'probedAt': '2026-11-26T00:00:00+08:00'}
    with respx.mock(assert_all_called=False) as mock:
        sidecar_up(mock)
        mock.get(f'{SIDECAR}/clients').mock(return_value=httpx.Response(200, json=payload))
        response = await client.get('/api/clients')
    assert response.status_code == 200, response.text
    assert response.json()['clients'] == []
