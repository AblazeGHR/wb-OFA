"""sidecar 进程守护：随主服务 lifespan 拉起、健康探测、退出时 terminate。

原则（`docs/ARCHITECTURE.md` §2、sidecar README §4）：
- **崩溃不拖垮主服务**：所有异常在这里吞掉并记日志，切号类接口由调用方返回
  `sidecar_unavailable`；
- **拉起失败不致命**：`/health` 最多探 3 次（0.1/0.3/0.6s 退避），失败就标记 down；
- **退出顺序**：主服务退出前 `terminate()`，避免残留进程占住 7871；
- **按需重启**：进程已死时，下一次 `ensure_ready()` 在冷却期（30s）外尝试重启一次，
  失败即回到 down，不每请求狂拉。

`OFA_SIDECAR_BIN` 指定可执行文件；`OFA_SIDECAR_AUTOSTART=false` 可完全交给外部管理。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from ..config import Settings
from .client import SidecarClient, SidecarError

log = logging.getLogger(__name__)

# 启动健康探测的退避（最多 3 次，与任务书一致）
_HEALTH_DELAYS = (0.1, 0.3, 0.6)
_RESTART_COOLDOWN_SEC = 30.0
_STOP_TIMEOUT_SEC = 5.0

Spawn = Callable[[list[str], dict[str, str]], Any]


_SIDECAR_LOG_MAX_BYTES = 5 * 1024 * 1024


def _default_spawn(command: list[str], env: dict[str, str]) -> subprocess.Popen:
    """拉起 sidecar；stderr 落到 `$OFA_SIDECAR_LOG`，否则下次崩溃没有现场。"""
    stderr: Any = subprocess.DEVNULL
    handle = None
    log_path = env.get('OFA_SIDECAR_LOG')
    if log_path:
        try:
            path = Path(log_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > _SIDECAR_LOG_MAX_BYTES:
                path.write_bytes(b'')
            handle = path.open('ab')
            stderr = handle
        except OSError:
            stderr = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            command,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    finally:
        if handle is not None:
            handle.close()
    return proc


def _listening_pid(port: int) -> int | None:
    """Windows：返回监听指定端口的 PID；失败/非 Windows 返回 None。"""
    if sys.platform != 'win32':
        return None
    try:
        output = subprocess.run(
            ['netstat', '-ano', '-p', 'tcp'],
            capture_output=True,
            text=True,
            errors='replace',
            timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        ).stdout
    except Exception:  # noqa: BLE001 - 诊断失败不影响主流程
        return None
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[3].upper() != 'LISTENING':
            continue
        local = parts[1]
        if local.rsplit(':', 1)[-1] == str(port):
            try:
                return int(parts[4])
            except ValueError:
                continue
    return None


def _kill_stale_sidecar(port: int) -> bool:
    """只杀确认是 ofa-sidecar 的端口占用者；其它进程绝不碰。"""
    pid = _listening_pid(port)
    if pid is None:
        return False
    try:
        info = subprocess.run(
            ['tasklist', '/FI', f'PID eq {pid}', '/FO', 'CSV', '/NH'],
            capture_output=True,
            text=True,
            errors='replace',
            timeout=5,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        ).stdout.lower()
    except Exception:  # noqa: BLE001
        return False
    if 'ofa-sidecar' not in info:
        log.warning('端口 %s 被非 ofa-sidecar 进程占用（pid=%s），不自动替换', port, pid)
        return False
    try:
        subprocess.run(
            ['taskkill', '/PID', str(pid), '/T', '/F'],
            capture_output=True,
            text=True,
            errors='replace',
            timeout=8,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        log.warning('已终止与当前 token 不匹配的残留 sidecar（pid=%s port=%s）', pid, port)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning('终止残留 sidecar 失败：%s', type(exc).__name__)
        return False


class SidecarSupervisor:
    def __init__(
        self,
        settings: Settings,
        client: SidecarClient,
        *,
        spawn: Spawn | None = None,
    ) -> None:
        self.settings = settings
        self.client = client
        self._spawn = spawn or _default_spawn
        self._proc: Any = None
        self._state = 'stopped'  # stopped | starting | ready | failed
        self._last_start_at = 0.0
        # 本进程内复用同一个 token：崩溃重启/重复 start() 不能换掉外部实例的密钥
        self._token: str | None = settings.sidecar_token

    # ── 状态 ─────────────────────────────────────────────
    @property
    def state(self) -> str:
        return self._state

    @property
    def status(self) -> str:
        """对外只暴露契约里的两态：`ready` / `down`。"""
        return 'ready' if self._state == 'ready' else 'down'

    @property
    def running(self) -> bool:
        proc = self._proc
        if proc is None:
            return False
        return proc.poll() is None

    def info(self) -> dict[str, Any]:
        return {
            'state': self._state,
            'status': self.status,
            'autostart': self.settings.sidecar_autostart,
            'binary': str(self.settings.sidecar_binary),
            'pid': getattr(self._proc, 'pid', None) if self.running else None,
        }

    # ── 生命周期 ─────────────────────────────────────────
    async def start(self) -> bool:
        """按配置拉起 sidecar；返回是否 ready。任何失败都只记日志。"""
        # 已经在跑（本进程拉起）时沿用现有 token：再次 start() 不能换掉子进程的密钥
        if self.running:
            return await self._wait_health('sidecar 已在运行')

        token = self._token
        if token is None and self.settings.sidecar_autostart:
            token = secrets.token_urlsafe(32)
            self._token = token
            log.info('sidecar 访问 token 已生成（仅注入子进程环境）')
        # 外部（或预先指定）的 token：只放进内存，不下发、不落日志
        self.client.set_token(token)

        if not self.settings.sidecar_autostart:
            log.info('sidecar 自动启动已关闭（OFA_SIDECAR_AUTOSTART=false）')
            self._state = 'stopped'
            return False
        # 端口上已经有 sidecar（外部脚本/上一次未被回收）：先验 token 再决定复用。
        try:
            existing = await self.client.health()
        except SidecarError:
            existing = None
        if isinstance(existing, dict) and existing.get('ok'):
            if token:
                try:
                    await self.client.clients()  # 需要鉴权的轻量读接口，验证 token 是否一致
                except SidecarError as exc:
                    # client 会把未映射的 401 归到 502，不能只看 http_status
                    if exc.code != 'unauthorized':
                        log.warning('复用 sidecar 的鉴权校验失败：%s', exc.code)
                        self._state = 'failed'
                        return False
                    log.warning(
                        '检测到端口 %s 上的 sidecar 与当前 token 不匹配，尝试替换',
                        self.settings.sidecar_port,
                    )
                    if not _kill_stale_sidecar(self.settings.sidecar_port):
                        self._state = 'failed'
                        return False
                    await asyncio.sleep(0.3)
                else:
                    self._state = 'ready'
                    log.info(
                        '检测到已在运行的 sidecar，直接复用（不由本进程管理，退出时不会 terminate）：coreVersion=%s',
                        existing.get('coreVersion'),
                    )
                    return True
            else:
                self._state = 'ready'
                log.info(
                    '检测到已在运行的 sidecar，直接复用（不由本进程管理，退出时不会 terminate）：coreVersion=%s',
                    existing.get('coreVersion'),
                )
                return True

        # 走到这里说明健康检查/鉴权没通过；端口仍有监听时先清掉残留实例，
        # 否则新进程绑不上端口，随后 _wait_health 可能反过来把旧实例当成自己的。
        if token and _listening_pid(self.settings.sidecar_port) is not None:
            log.warning('端口 %s 仍被占用，清理未通过鉴权的残留 sidecar', self.settings.sidecar_port)
            if not _kill_stale_sidecar(self.settings.sidecar_port):
                self._state = 'failed'
                return False
            await asyncio.sleep(0.3)

        binary = Path(self.settings.sidecar_binary)
        if not binary.is_file():
            log.warning('sidecar 可执行文件不存在：%s（切号类接口将返回 sidecar_unavailable）', binary)
            self._state = 'failed'
            return False

        self._state = 'starting'
        command = [str(binary), '--port', str(self.settings.sidecar_port)]
        env = dict(os.environ)
        if token:
            env['OFA_SIDECAR_TOKEN'] = token
        env['OFA_SIDECAR_LOG'] = str(
            Path(self.settings.data_dir) / 'logs' / 'sidecar.log'
        )
        try:
            self._proc = self._spawn(command, env)
        except Exception as exc:  # noqa: BLE001 - 拉不起来不算致命
            log.warning('sidecar 启动失败：%s', type(exc).__name__)
            self._state = 'failed'
            self._proc = None
            return False
        self._last_start_at = time.monotonic()
        log.info('sidecar 已拉起：pid=%s port=%s', getattr(self._proc, 'pid', '?'), self.settings.sidecar_port)
        ready = await self._wait_health('sidecar 健康检查')
        if ready and token:
            try:
                await self.client.clients()
            except SidecarError as exc:
                log.warning('sidecar 鉴权校验失败（%s），清理并标记 down', exc.code)
                _kill_stale_sidecar(self.settings.sidecar_port)
                ready = False
        self._state = 'ready' if ready else 'failed'
        if not ready:
            log.warning('sidecar 健康检查/鉴权未通过（可能仍在启动），切号类接口暂不可用')
        return ready

    async def stop(self) -> None:
        """终止 sidecar（先 terminate，超时再 kill）。关闭阶段不抛异常。"""
        proc, self._proc = self._proc, None
        self._state = 'stopped'
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.terminate()
                await asyncio.to_thread(proc.wait, _STOP_TIMEOUT_SEC)
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
            log.info('sidecar 已终止')

    async def ensure_ready(self, *, restart: bool = True) -> bool:
        """调用前确认 sidecar 可用；必要时（冷却期外）重启一次。绝不抛异常。"""
        try:
            if self._proc is not None and not self.running:
                # 进程已退出：崩溃/被外部杀掉
                log.warning('sidecar 进程已退出（returncode=%s）', _returncode(self._proc))
                self._proc = None
                self._state = 'stopped'

            # 无论托管与否都探一次 health：状态要反映真实可达性（外部启动的 sidecar 也算）
            try:
                payload = await self.client.health()
            except SidecarError:
                payload = None
            if isinstance(payload, dict) and payload.get('ok'):
                self._state = 'ready'
                return True
            if self.running or self._state == 'ready':
                self._state = 'failed'

            if not restart or not self.settings.sidecar_autostart:
                return False
            if time.monotonic() - self._last_start_at < _RESTART_COOLDOWN_SEC and self._last_start_at > 0:
                return False
            return await self.start()
        except Exception as exc:  # noqa: BLE001 - 守护逻辑自身异常不能影响主服务
            log.warning('sidecar 守护检查异常：%s', type(exc).__name__)
            self._state = 'failed'
            return False

    def note_unavailable(self) -> None:
        """调用方确认 sidecar 不可达时同步状态（让 /api/health 立刻反映 down）。"""
        if not self.running:
            self._state = 'failed'

    # ── 内部 ─────────────────────────────────────────────
    async def _wait_health(self, reason: str) -> bool:
        attempts = max(1, int(self.settings.sidecar_health_attempts))
        for index in range(attempts):
            delay = _HEALTH_DELAYS[min(index, len(_HEALTH_DELAYS) - 1)]
            if index:
                await asyncio.sleep(delay)
            try:
                payload = await self.client.health()
            except SidecarError:
                continue
            if isinstance(payload, dict) and payload.get('ok'):
                log.info('%s：sidecar 就绪（coreVersion=%s）', reason, payload.get('coreVersion'))
                return True
        return False

def _returncode(proc: Any) -> Any:
    try:
        return proc.returncode
    except Exception:  # noqa: BLE001
        return None
