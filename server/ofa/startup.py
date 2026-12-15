"""Windows 当前用户级开机自启（HKCU Run）。

设计：
- 注册表只写当前用户：`HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run` 的 `OFA` 值；
- 实际执行链：`wscript.exe "<data_dir>\\autostart.vbs"` → VBS 用 `WScript.Shell.Run`
  隐藏窗口调用 `autostart.cmd` → cmd 设环境变量并启动 `python -m ofa.cli serve`；
- 关闭只删注册表值，**保留已生成脚本**（下次开启覆盖），避免误删用户目录里的文件；
- 所有注入路径/命令拒绝 `"`、CR/LF，防止命令行拼接逃逸；
- 非 Windows：`supported=false`，开启/关闭都报结构化错误。
"""
from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .config import Settings

log = logging.getLogger(__name__)

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
VALUE_NAME = 'OFA'
CMD_NAME = 'autostart.cmd'
VBS_NAME = 'autostart.vbs'
LOG_NAME = 'autostart.log'
UNSUPPORTED_DETAIL = '仅支持 Windows 当前用户级开机自启'


class AutostartError(Exception):
    """自启配置失败（API 层转 500 `autostart_failed`）。"""

    def __init__(self, message: str, *, code: str = 'autostart_failed') -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class RunRegistry(Protocol):
    """HKCU Run 值的最小读写接口（测试注入假实现）。"""

    def read(self) -> str | None: ...

    def write(self, value: str) -> None: ...

    def delete(self) -> None: ...


class WindowsRunRegistry:
    """真实注册表实现；`winreg` 延迟导入，非 Windows 不 ImportError。"""

    def __init__(self, key: str = RUN_KEY, name: str = VALUE_NAME) -> None:
        self.key = key
        self.name = name

    def read(self) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_READ) as handle:
                value, _kind = winreg.QueryValueEx(handle, self.name)
        except FileNotFoundError:
            return None
        return str(value)

    def write(self, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_SET_VALUE
        ) as handle:
            winreg.SetValueEx(handle, self.name, 0, winreg.REG_SZ, value)

    def delete(self) -> None:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, self.key, 0, winreg.KEY_SET_VALUE
            ) as handle:
                winreg.DeleteValue(handle, self.name)
        except FileNotFoundError:
            # 值不存在视为已关闭（幂等）
            pass


def _safe_text(value: Path | str, label: str) -> str:
    text = str(value)
    if not text:
        raise AutostartError(f'{label} 为空，无法生成自启命令')
    if '"' in text:
        raise AutostartError(f'{label} 含有非法双引号，拒绝写入自启命令')
    if '\r' in text or '\n' in text:
        raise AutostartError(f'{label} 含有换行符，拒绝写入自启命令')
    return text


@dataclass(frozen=True, slots=True)
class AutostartPaths:
    data_dir: Path
    cmd: Path
    vbs: Path
    log: Path


class AutostartService:
    def __init__(
        self,
        settings: Settings,
        *,
        platform: str | None = None,
        registry: RunRegistry | None = None,
        python_executable: str | None = None,
    ) -> None:
        self.settings = settings
        self.platform = platform or sys.platform
        self._registry = registry
        self._python = python_executable or sys.executable

    @property
    def supported(self) -> bool:
        return self.platform == 'win32'

    @property
    def registry(self) -> RunRegistry:
        if self._registry is None:
            self._registry = WindowsRunRegistry()
        return self._registry

    # ── 路径与命令 ───────────────────────────────────────
    def paths(self) -> AutostartPaths:
        data_dir = Path(self.settings.data_dir)
        return AutostartPaths(
            data_dir=data_dir,
            cmd=data_dir / CMD_NAME,
            vbs=data_dir / VBS_NAME,
            log=data_dir / 'logs' / LOG_NAME,
        )

    def expected_command(self) -> str:
        paths = self.paths()
        vbs = _safe_text(paths.vbs, 'VBS 路径')
        return f'wscript.exe "{vbs}"'

    # ── 状态 ─────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        if not self.supported:
            return {'supported': False, 'enabled': False, 'detail': UNSUPPORTED_DETAIL}
        expected = self.expected_command()
        try:
            current = self.registry.read()
        except Exception as exc:  # noqa: BLE001 - 注册表异常转结构化错误
            raise AutostartError(f'读取注册表失败：{type(exc).__name__}') from None
        if current is None:
            return {'supported': True, 'enabled': False, 'detail': '未启用'}
        return {
            'supported': True,
            'enabled': current.strip() == expected,
            'detail': current,
        }

    # ── 开启 / 关闭 ──────────────────────────────────────
    def enable(self) -> dict[str, Any]:
        if not self.supported:
            raise AutostartError(UNSUPPORTED_DETAIL)
        paths = self.paths()
        expected = self.expected_command()
        try:
            paths.data_dir.mkdir(parents=True, exist_ok=True)
            paths.log.parent.mkdir(parents=True, exist_ok=True)
            paths.cmd.write_text(self._cmd_content(paths), encoding='utf-8')
            paths.vbs.write_text(self._vbs_content(paths), encoding='utf-8')
        except AutostartError:
            raise
        except OSError as exc:
            raise AutostartError(f'写入自启脚本失败：{type(exc).__name__}') from None
        try:
            self.registry.write(expected)
        except Exception as exc:  # noqa: BLE001 - 注册表异常转结构化错误
            raise AutostartError(f'写入注册表失败：{type(exc).__name__}') from None
        log.info('开机自启已开启（HKCU Run %s）', VALUE_NAME)
        return self.status()

    def disable(self) -> dict[str, Any]:
        if not self.supported:
            raise AutostartError(UNSUPPORTED_DETAIL)
        try:
            self.registry.delete()
        except Exception as exc:  # noqa: BLE001
            raise AutostartError(f'删除注册表值失败：{type(exc).__name__}') from None
        log.info('开机自启已关闭（保留已生成脚本）')
        return self.status()

    # ── 脚本内容 ─────────────────────────────────────────
    def _cmd_content(self, paths: AutostartPaths) -> str:
        data_dir = _safe_text(paths.data_dir, '数据目录')
        sidecar = _safe_text(self.settings.sidecar_binary, 'sidecar 路径')
        repo_root = _safe_text(self.settings.repo_root, '仓库目录')
        python = _safe_text(self._python, 'Python 路径')
        host = _safe_text(self.settings.host, '监听地址')
        log_file = _safe_text(paths.log, '日志路径')
        port = int(self.settings.port)
        if getattr(sys, 'frozen', False):
            launch = f'"{python}" serve --host "{host}" --port {port}'
        else:
            launch = f'"{python}" -m ofa.cli serve --host "{host}" --port {port}'
        return (
            '@echo off\r\n'
            f'set "OFA_DATA_DIR={data_dir}"\r\n'
            f'set "OFA_SIDECAR_BIN={sidecar}"\r\n'
            f'cd /d "{repo_root}"\r\n'
            f'{launch} >> "{log_file}" 2>&1\r\n'
        )

    def _vbs_content(self, paths: AutostartPaths) -> str:
        cmd = _safe_text(paths.cmd, 'CMD 路径')
        return (
            'Option Explicit\r\n'
            'Dim shell\r\n'
            'Set shell = CreateObject("WScript.Shell")\r\n'
            f'shell.Run """" & "{cmd}" & """", 0, False\r\n'
        )
