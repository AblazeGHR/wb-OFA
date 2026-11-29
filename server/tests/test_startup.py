"""Windows 当前用户级开机自启：注册表值、脚本内容、幂等与结构化错误。"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from ofa.config import Settings
from ofa.startup import AutostartError, AutostartService


class FakeRegistry:
    def __init__(self, value: str | None = None) -> None:
        self.value = value
        self.writes: list[str] = []
        self.deletes = 0

    def read(self) -> str | None:
        return self.value

    def write(self, value: str) -> None:
        self.writes.append(value)
        self.value = value

    def delete(self) -> None:
        self.deletes += 1
        self.value = None


class FailingRegistry(FakeRegistry):
    def read(self) -> str | None:
        raise OSError('boom')

    def write(self, value: str) -> None:
        raise OSError('disk full')


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / 'data',
        repo_root=tmp_path / 'repo',
        sidecar_bin=tmp_path / 'bin' / 'ofa-sidecar.exe',
    )


def make_service(settings: Settings, registry: FakeRegistry | None = None, *, platform='win32'):
    return AutostartService(
        settings,
        platform=platform,
        registry=registry if registry is not None else FakeRegistry(),
        python_executable=r'C:\Python312\python.exe',
    )


def test_enable_writes_scripts_and_registers_expected_command(tmp_path) -> None:
    settings = make_settings(tmp_path)
    registry = FakeRegistry()
    service = make_service(settings, registry)
    status = service.enable()

    paths = service.paths()
    expected = f'wscript.exe "{paths.vbs}"'
    assert status == {'supported': True, 'enabled': True, 'detail': expected}
    assert registry.value == expected
    assert registry.writes == [expected]
    assert paths.cmd.is_file() and paths.vbs.is_file()

    cmd = paths.cmd.read_text(encoding='utf-8')
    assert cmd.startswith('@echo off')
    assert f'set "OFA_DATA_DIR={settings.data_dir}"' in cmd
    assert f'set "OFA_SIDECAR_BIN={settings.sidecar_binary}"' in cmd
    assert f'cd /d "{settings.repo_root}"' in cmd
    assert (
        f'"C:\\Python312\\python.exe" -m ofa.cli serve --host "{settings.host}"'
        f' --port {settings.port} >> "{paths.log}" 2>&1'
    ) in cmd

    vbs = paths.vbs.read_text(encoding='utf-8')
    assert 'CreateObject("WScript.Shell")' in vbs
    assert f'shell.Run """" & "{paths.cmd}" & """", 0, False' in vbs


def test_enable_is_idempotent(tmp_path) -> None:
    registry = FakeRegistry()
    service = make_service(make_settings(tmp_path), registry)
    service.enable()
    service.enable()
    assert len(registry.writes) == 2
    assert registry.value == service.expected_command()
    assert service.status()['enabled'] is True


def test_status_compares_exact_registry_value(tmp_path) -> None:
    service = make_service(make_settings(tmp_path), FakeRegistry())
    assert service.status() == {'supported': True, 'enabled': False, 'detail': '未启用'}

    service.registry.value = 'wscript.exe "C:\\old\\autostart.vbs"'
    status = service.status()
    assert status['enabled'] is False
    assert status['detail'] == 'wscript.exe "C:\\old\\autostart.vbs"'


def test_disable_deletes_value_but_keeps_files(tmp_path) -> None:
    registry = FakeRegistry()
    service = make_service(make_settings(tmp_path), registry)
    service.enable()
    paths = service.paths()

    status = service.disable()
    assert status['enabled'] is False
    assert registry.value is None
    assert registry.deletes == 1
    assert paths.cmd.is_file() and paths.vbs.is_file()

    service.disable()  # 幂等
    assert registry.deletes == 2


def test_non_windows_is_unsupported(tmp_path) -> None:
    registry = FakeRegistry()
    service = make_service(make_settings(tmp_path), registry, platform='linux')
    status = service.status()
    assert status['supported'] is False
    assert status['enabled'] is False
    with pytest.raises(AutostartError) as caught:
        service.enable()
    assert caught.value.code == 'autostart_failed'
    assert registry.writes == []


def test_path_with_quote_is_rejected(tmp_path) -> None:
    settings = dataclasses.replace(make_settings(tmp_path), data_dir=tmp_path / 'a"b')
    registry = FakeRegistry()
    service = make_service(settings, registry)
    with pytest.raises(AutostartError) as caught:
        service.enable()
    assert '双引号' in caught.value.message
    assert registry.writes == []


def test_registry_write_failure_is_structured(tmp_path) -> None:
    service = make_service(make_settings(tmp_path), FailingRegistry())
    with pytest.raises(AutostartError) as caught:
        service.enable()
    assert '注册表' in caught.value.message


def test_registry_read_failure_is_structured(tmp_path) -> None:
    service = make_service(make_settings(tmp_path), FailingRegistry())
    with pytest.raises(AutostartError) as caught:
        service.status()
    assert '读取注册表失败' in caught.value.message


def test_file_write_failure_is_structured(tmp_path) -> None:
    blocked = tmp_path / 'blocked'
    blocked.write_text('not a dir', encoding='utf-8')
    settings = dataclasses.replace(make_settings(tmp_path), data_dir=blocked)
    service = make_service(settings, FakeRegistry())
    with pytest.raises(AutostartError) as caught:
        service.enable()
    assert '写入自启脚本失败' in caught.value.message
