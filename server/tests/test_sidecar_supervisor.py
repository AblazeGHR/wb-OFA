"""sidecar 守护：启停、健康退避、崩溃隔离、冷却重启。"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from ofa.sidecar.client import SidecarError
from ofa.sidecar import supervisor as supervisor_module
from ofa.sidecar.supervisor import SidecarSupervisor


@pytest.fixture(autouse=True)
def _never_touch_real_port(monkeypatch):
    """supervisor 单测绝不能探测/杀死本机 7871 上的真实 sidecar。"""
    import ofa.sidecar.supervisor as supervisor_module

    monkeypatch.setattr(supervisor_module, '_listening_pid', lambda port: None)
    monkeypatch.setattr(supervisor_module, '_kill_stale_sidecar', lambda port: True)


class FakeProc:
    def __init__(self, pid: int = 4242, poll_result: int | None = None) -> None:
        self.pid = pid
        self._poll = poll_result
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self):
        return self._poll

    def terminate(self) -> None:
        self.terminated = True
        self._poll = 0

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return 0

    @property
    def returncode(self):
        return self._poll


class FakeClient:
    """按顺序返回 health 结果；元素是异常时抛出（用于模拟「尚未启动」）。"""

    token: str | None = None

    def set_token(self, token: str | None) -> None:
        self.token = token

    def __init__(
        self,
        results=None,
        error: Exception | None = None,
        default=None,
        *,
        clients_error: Exception | None = None,
    ) -> None:
        self.results = list(results if results is not None else [{'ok': True}])
        self.error = error
        self.default = default if default is not None else SidecarError(
            'sidecar_unavailable', 'down', status=503
        )
        self.clients_error = clients_error
        self.calls = 0
        self.clients_calls = 0

    async def health(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        item = self.results.pop(0) if self.results else self.default
        if isinstance(item, Exception):
            raise item
        return item

    async def clients(self):
        self.clients_calls += 1
        if self.clients_error is not None:
            raise self.clients_error
        return {'clients': []}


def sidecar_settings(settings, tmp_path, *, autostart: bool, binary: Path | None = None):
    return dataclasses.replace(
        settings,
        sidecar_autostart=autostart,
        sidecar_bin=binary,
    )


async def test_autostart_disabled_does_not_spawn(settings) -> None:
    settings = dataclasses.replace(settings, sidecar_autostart=False)
    spawned: list[list[str]] = []
    supervisor = SidecarSupervisor(settings, FakeClient(), spawn=lambda cmd, env: spawned.append(cmd))
    assert await supervisor.start() is False
    assert spawned == []
    assert supervisor.status == 'down'


async def test_missing_binary_reports_down_without_raise(settings, tmp_path) -> None:
    missing = tmp_path / 'nope.exe'
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=missing)
    down = SidecarError('sidecar_unavailable', 'down', status=503)
    supervisor = SidecarSupervisor(settings, FakeClient([down]), spawn=lambda cmd, env: pytest.fail('不应尝试启动'))
    assert await supervisor.start() is False
    assert supervisor.status == 'down'
    assert supervisor.state == 'failed'


async def test_start_spawns_and_becomes_ready(settings, tmp_path) -> None:
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    proc = FakeProc(pid=99)
    down = SidecarError('sidecar_unavailable', 'down', status=503)
    client = FakeClient([down, {'ok': True, 'coreVersion': '0.1.57'}])
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: proc)

    assert await supervisor.start() is True
    assert supervisor.status == 'ready'
    assert supervisor.running is True
    assert supervisor.info()['pid'] == 99


async def test_start_gives_up_after_three_attempts(settings, tmp_path, monkeypatch) -> None:
    import ofa.sidecar.supervisor as supervisor_module

    monkeypatch.setattr(supervisor_module, '_HEALTH_DELAYS', (0.0, 0.0, 0.0))
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    client = FakeClient(error=SidecarError('sidecar_unavailable', 'down', status=503))
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: FakeProc())

    assert await supervisor.start() is False
    assert client.calls == 4  # 1 次复用探测 + 3 次启动探测（最多 3 次）
    assert supervisor.status == 'down'


async def test_stop_terminates_process(settings, tmp_path) -> None:
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    proc = FakeProc()
    down = SidecarError('sidecar_unavailable', 'down', status=503)
    supervisor = SidecarSupervisor(settings, FakeClient([down, {'ok': True}]), spawn=lambda cmd, env: proc)
    await supervisor.start()
    await supervisor.stop()
    assert proc.terminated is True
    assert proc.waited is True
    assert supervisor.status == 'down'
    assert supervisor.running is False


async def test_crash_is_detected_and_does_not_raise(settings, tmp_path) -> None:
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    proc = FakeProc()
    down = SidecarError('sidecar_unavailable', 'down', status=503)
    supervisor = SidecarSupervisor(settings, FakeClient([down, {'ok': True}]), spawn=lambda cmd, env: proc)
    await supervisor.start()
    proc._poll = 1  # 模拟进程崩溃
    assert await supervisor.ensure_ready() is False
    assert supervisor.status == 'down'
    assert supervisor.running is False


async def test_dead_process_is_restarted_outside_cooldown(settings, tmp_path) -> None:
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    procs = [FakeProc(pid=1), FakeProc(pid=2)]
    calls: list[list[str]] = []

    def spawn(cmd, env):
        calls.append(cmd)
        return procs[len(calls) - 1]

    down = SidecarError('sidecar_unavailable', 'down', status=503)
    supervisor = SidecarSupervisor(
        settings,
        FakeClient([down, {'ok': True}, down, down, {'ok': True}], default={'ok': True}),
        spawn=spawn,
    )
    await supervisor.start()
    procs[0]._poll = 1  # 崩溃
    supervisor._last_start_at = 0.0  # 跳过冷却（等价于崩溃已过去 30s）
    assert await supervisor.ensure_ready() is True
    assert len(calls) == 2
    assert supervisor.info()['pid'] == 2


async def test_restart_is_rate_limited_within_cooldown(settings, tmp_path) -> None:
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    proc = FakeProc()
    calls: list[list[str]] = []

    def spawn(cmd, env):
        calls.append(cmd)
        return proc

    down = SidecarError('sidecar_unavailable', 'down', status=503)
    supervisor = SidecarSupervisor(settings, FakeClient([down, {'ok': True}]), spawn=spawn)
    await supervisor.start()
    proc._poll = 1
    assert await supervisor.ensure_ready() is False
    assert len(calls) == 1  # 冷却期内不重启
    assert supervisor.status == 'down'


async def test_health_failure_while_process_alive_marks_failed(settings, tmp_path, monkeypatch) -> None:
    import ofa.sidecar.supervisor as supervisor_module

    monkeypatch.setattr(supervisor_module, '_HEALTH_DELAYS', (0.0, 0.0, 0.0))
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    down = SidecarError('sidecar_unavailable', 'down', status=503)
    client = FakeClient([down, {'ok': True}])
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: FakeProc())
    await supervisor.start()
    client.error = SidecarError('sidecar_unavailable', 'down', status=503)
    assert await supervisor.ensure_ready(restart=False) is False
    assert supervisor.state == 'failed'


async def test_info_reports_configuration(settings) -> None:
    supervisor = SidecarSupervisor(settings, FakeClient())
    info = supervisor.info()
    assert info['autostart'] is False
    assert info['status'] == 'down'
    assert info['binary'].endswith('ofa-sidecar.exe')


async def test_start_adopts_already_running_sidecar(settings, tmp_path) -> None:
    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(settings, sidecar_autostart=True, sidecar_bin=binary)
    spawned: list[list[str]] = []
    client = FakeClient([{'ok': True, 'coreVersion': '0.1.57'}])
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: spawned.append(cmd))
    assert await supervisor.start() is True
    assert supervisor.status == 'ready'
    assert spawned == []  # 复用外部实例，不再拉一个
    await supervisor.stop()  # 未托管的进程不 terminate


async def test_stale_sidecar_with_wrong_token_is_replaced(settings, tmp_path, monkeypatch) -> None:
    """旧 sidecar 的 token 与新主服务不一致时必须替换，不能只看 /health。"""
    import ofa.sidecar.supervisor as supervisor_module

    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(
        settings, sidecar_autostart=True, sidecar_bin=binary, sidecar_token='new-token'
    )
    # 真实客户端会把 HTTP 401 映射为 SidecarError(status=502, code=unauthorized)
    unauthorized = SidecarError('unauthorized', '缺少或错误的 X-OFA-Sidecar-Token', status=502)
    client = FakeClient([{'ok': True}, {'ok': True}], clients_error=unauthorized)
    spawned: list[list[str]] = []

    def spawn(cmd, env):
        client.clients_error = None  # 新实例与当前 token 一致
        spawned.append(cmd)
        return FakeProc()

    monkeypatch.setattr(supervisor_module, '_kill_stale_sidecar', lambda port: True)
    supervisor = SidecarSupervisor(settings, client, spawn=spawn)

    assert await supervisor.start() is True
    assert supervisor.status == 'ready'
    assert client.clients_calls == 2  # 旧实例 401 + 新实例校验通过
    assert len(spawned) == 1


async def test_stale_sidecar_not_replaced_when_kill_refused(settings, tmp_path, monkeypatch) -> None:
    import ofa.sidecar.supervisor as supervisor_module

    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(
        settings, sidecar_autostart=True, sidecar_bin=binary, sidecar_token='new-token'
    )
    unauthorized = SidecarError('unauthorized', 'token mismatch', status=401)
    client = FakeClient([{'ok': True}], clients_error=unauthorized)
    spawned: list[list[str]] = []
    monkeypatch.setattr(supervisor_module, '_kill_stale_sidecar', lambda port: False)
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: spawned.append(cmd))

    assert await supervisor.start() is False
    assert supervisor.status == 'down'
    assert spawned == []

async def test_occupied_port_is_cleared_before_spawn(settings, tmp_path, monkeypatch) -> None:
    """健康检查失败但端口仍被旧 sidecar 占用：必须先清理，避免新进程绑不上端口。"""
    import ofa.sidecar.supervisor as supervisor_module

    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(
        settings, sidecar_autostart=True, sidecar_bin=binary, sidecar_token='tok'
    )
    down = SidecarError('sidecar_unavailable', 'down', status=503)
    client = FakeClient([down, {'ok': True}])
    killed: list[int] = []
    spawned: list[list[str]] = []
    monkeypatch.setattr(supervisor_module, '_listening_pid', lambda port: 12345)
    monkeypatch.setattr(
        supervisor_module, '_kill_stale_sidecar', lambda port: killed.append(port) or True
    )
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: spawned.append(cmd))

    assert await supervisor.start() is True
    assert killed == [settings.sidecar_port]
    assert len(spawned) == 1


async def test_spawned_sidecar_with_wrong_token_is_not_marked_ready(
    settings, tmp_path, monkeypatch
) -> None:
    import ofa.sidecar.supervisor as supervisor_module

    binary = tmp_path / 'ofa-sidecar.exe'
    binary.write_bytes(b'dummy')
    settings = dataclasses.replace(
        settings, sidecar_autostart=True, sidecar_bin=binary, sidecar_token='tok'
    )
    unauthorized = SidecarError('unauthorized', 'token mismatch', status=401)
    client = FakeClient([{'ok': True}, {'ok': True}], clients_error=unauthorized)
    killed: list[int] = []
    monkeypatch.setattr(supervisor_module, '_listening_pid', lambda port: None)
    monkeypatch.setattr(
        supervisor_module, '_kill_stale_sidecar', lambda port: killed.append(port) or True
    )
    supervisor = SidecarSupervisor(settings, client, spawn=lambda cmd, env: FakeProc())

    assert await supervisor.start() is False
    assert supervisor.status == 'down'
    assert killed  # 鉴权失败的实例被清理

def test_default_spawn_writes_sidecar_stderr_to_log(tmp_path) -> None:
    import sys

    log_path = tmp_path / 'logs' / 'sidecar.log'
    env = dict(os.environ, OFA_SIDECAR_LOG=str(log_path))
    proc = supervisor_module._default_spawn(
        [sys.executable, '-c', 'import sys; sys.stderr.write("sidecar-boom")'], env
    )
    proc.wait(timeout=10)
    assert log_path.is_file()
    assert 'sidecar-boom' in log_path.read_text(encoding='utf-8', errors='replace')
