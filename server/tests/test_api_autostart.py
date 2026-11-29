"""GET/PUT /api/system/autostart：形状、非 Windows 422、服务错误 500。"""
from __future__ import annotations

import pytest

from ofa.api import system as system_api
from ofa.startup import AutostartError


class FakeService:
    def __init__(self, *, supported: bool = True, enabled: bool = False, error=None) -> None:
        self.supported = supported
        self.enabled = enabled
        self.error = error
        self.calls: list[str] = []

    def status(self):
        if self.error is not None:
            raise self.error
        return {'supported': self.supported, 'enabled': self.enabled, 'detail': 'detail-text'}

    def enable(self):
        self.calls.append('enable')
        if self.error is not None:
            raise self.error
        self.enabled = True
        return self.status()

    def disable(self):
        self.calls.append('disable')
        if self.error is not None:
            raise self.error
        self.enabled = False
        return self.status()


@pytest.fixture
def override(app):
    def install(service: FakeService) -> FakeService:
        app.dependency_overrides[system_api.get_autostart_service] = lambda: service
        return service

    yield install
    app.dependency_overrides.pop(system_api.get_autostart_service, None)


async def test_get_autostart(client, override) -> None:
    override(FakeService(supported=True, enabled=True))
    response = await client.get('/api/system/autostart')
    assert response.status_code == 200
    assert response.json() == {'supported': True, 'enabled': True, 'detail': 'detail-text'}


async def test_put_enable(client, override) -> None:
    service = override(FakeService(enabled=False))
    response = await client.put('/api/system/autostart', json={'enabled': True})
    assert response.status_code == 200
    assert service.calls == ['enable']
    assert response.json()['enabled'] is True


async def test_put_disable(client, override) -> None:
    service = override(FakeService(enabled=True))
    response = await client.put('/api/system/autostart', json={'enabled': False})
    assert response.status_code == 200
    assert service.calls == ['disable']
    assert response.json()['enabled'] is False


async def test_put_non_windows_is_422(client, override) -> None:
    service = override(FakeService(supported=False))
    response = await client.put('/api/system/autostart', json={'enabled': True})
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'
    assert service.calls == []


async def test_put_service_error_is_500(client, override) -> None:
    override(FakeService(error=AutostartError('注册表写入失败：PermissionError')))
    response = await client.put('/api/system/autostart', json={'enabled': True})
    assert response.status_code == 500
    assert response.json()['error']['code'] == 'autostart_failed'


async def test_get_service_error_is_500(client, override) -> None:
    override(FakeService(error=AutostartError('读取注册表失败：OSError')))
    response = await client.get('/api/system/autostart')
    assert response.status_code == 500
    assert response.json()['error']['code'] == 'autostart_failed'


async def test_put_requires_boolean(client, override) -> None:
    service = override(FakeService())
    response = await client.put('/api/system/autostart', json={'enabled': 'yes'})
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'invalid_request'
    assert service.calls == []
