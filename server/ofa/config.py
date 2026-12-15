"""配置与路径。

唯一的配置入口：`Settings`。数据目录默认 `<repo>/data`，可用 `OFA_DATA_DIR` 覆盖；
监听地址默认 `127.0.0.1:7870`；设置 `OFA_ADMIN_TOKEN` 后 `/api/*` 需要 Bearer。

刻意不读 `~/.wb-switch`、workbuddy-manager 的 `data/`、`upstream/auths/`——
账号库是本服务的唯一真源（见 docs/ARCHITECTURE.md §4）。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from . import __version__

PACKAGE_ROOT = Path(__file__).resolve().parent
SERVER_ROOT = PACKAGE_ROOT.parent
REPO_ROOT = SERVER_ROOT.parent

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 7870

# sidecar（本机切号进程）：只绑回环，内部 HTTP
DEFAULT_SIDECAR_HOST = '127.0.0.1'
DEFAULT_SIDECAR_PORT = 7871
DEFAULT_SIDECAR_CONNECT_TIMEOUT_SEC = 2.0
DEFAULT_SIDECAR_READ_TIMEOUT_SEC = 30.0
DEFAULT_SIDECAR_HEALTH_ATTEMPTS = 3
DEFAULT_SWITCH_TIMEOUT_SEC = 600.0  # 单次切号上限 10 分钟（契约）
DEFAULT_SWITCH_POLL_SEC = 0.4
# 会话关联同步：单个副本的超时（sidecar 同步返回，多副本串行）
DEFAULT_SESSION_SYNC_TIMEOUT_SEC = 60.0
# 请求体上限：管理 API 1MB、网关 32MB（Cookie 之外的又一道资源防线）
DEFAULT_MAX_API_BODY_BYTES = 1024 * 1024
DEFAULT_MAX_GATEWAY_BODY_BYTES = 32 * 1024 * 1024
# 本地运维表保留策略
DEFAULT_JOBS_RETENTION_DAYS = 30
DEFAULT_JOBS_MAX_ROWS = 5000
DEFAULT_API_KEY_IPS_MAX_PER_KEY = 5000


def default_sidecar_bin(repo_root: Path | None = None) -> Path:
    """默认 sidecar 可执行文件。

    开发仓库：`<repo>/sidecar/target/release/ofa-sidecar[.exe]`；
    发布包：`<repo>/sidecar/ofa-sidecar[.exe]`（打包时复制到 exe 同级目录）。
    """
    name = 'ofa-sidecar.exe' if os.name == 'nt' else 'ofa-sidecar'
    if getattr(sys, 'frozen', False):
        beside_exe = Path(sys.executable).resolve().parent / 'sidecar' / name
        if beside_exe.is_file():
            return beside_exe
    root = Path(repo_root or REPO_ROOT)
    packaged = root / 'sidecar' / name
    if packaged.is_file():
        return packaged
    return root / 'sidecar' / 'target' / 'release' / name

# 扫码登录流程有效期（秒）。契约示例给出 5 分钟（22:00 → 22:05）。
# 参考实现 workbuddy-manager 放宽到 900 秒以兼容「手机号 + 短信验证码」登录，
# 那不在 M1 范围，这里按契约取 300，可用 OFA_LOGIN_FLOW_TTL 覆盖。
DEFAULT_LOGIN_FLOW_TTL_SEC = 300
# 流程结束后仍保留多久供查询（契约：完成后保留 10 分钟）。
DEFAULT_LOGIN_FLOW_RETENTION_SEC = 600
# 积分缓存 TTL（秒）与「过期」判定阈值（契约：超过 5 分钟未刷新即 stale）。
DEFAULT_CREDITS_CACHE_TTL_SEC = 60
DEFAULT_CREDITS_STALE_SEC = 300
# 上游超时（契约性能预算：连接 3s / 读取 10s）。
DEFAULT_HTTP_TIMEOUT_SEC = 10.0
DEFAULT_HTTP_CONNECT_TIMEOUT_SEC = 3.0
DEFAULT_POLL_INTERVAL_MS = 1500

# 网关（M3）：
# - 聊天流是长连接，读超时远大于普通接口（ARCHITECTURE §5 的 10s 预算只约束管理侧）；
# - 单请求最多尝试 3 个账号（首次 + 最多 2 次换号）；
# - 单账号在途上限 2，避免同一账号被并发打爆（上游按账号限流）。
DEFAULT_GATEWAY_CONNECT_TIMEOUT_SEC = 3.0
DEFAULT_GATEWAY_READ_TIMEOUT_SEC = 300.0
DEFAULT_GATEWAY_MAX_ATTEMPTS = 3
DEFAULT_GATEWAY_MAX_INFLIGHT = 2
DEFAULT_GATEWAY_STICKY_TTL_SEC = 300
DEFAULT_GATEWAY_SOFT_COOLDOWN_SEC = 60
DEFAULT_GATEWAY_HARD_COOLDOWN_SEC = 3600
DEFAULT_GATEWAY_SESSION_COOLDOWN_SEC = 1800
DEFAULT_GATEWAY_MODELS_TTL_SEC = 60


def _env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = (env.get(key) or '').strip().lower()
    if not raw:
        return default
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return default


def _env_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = (env.get(key) or '').strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = (env.get(key) or '').strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class Settings:
    """运行期配置（不可变；测试用独立 data 目录构造）。"""

    data_dir: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    admin_token: str | None = None
    version: str = __version__
    login_flow_ttl_sec: int = DEFAULT_LOGIN_FLOW_TTL_SEC
    login_flow_retention_sec: int = DEFAULT_LOGIN_FLOW_RETENTION_SEC
    credits_cache_ttl_sec: int = DEFAULT_CREDITS_CACHE_TTL_SEC
    credits_stale_sec: int = DEFAULT_CREDITS_STALE_SEC
    http_timeout_sec: float = DEFAULT_HTTP_TIMEOUT_SEC
    http_connect_timeout_sec: float = DEFAULT_HTTP_CONNECT_TIMEOUT_SEC
    poll_interval_ms: int = DEFAULT_POLL_INTERVAL_MS
    # ── 网关 ────────────────────────────────────────────
    gateway_connect_timeout_sec: float = DEFAULT_GATEWAY_CONNECT_TIMEOUT_SEC
    gateway_read_timeout_sec: float = DEFAULT_GATEWAY_READ_TIMEOUT_SEC
    gateway_max_attempts: int = DEFAULT_GATEWAY_MAX_ATTEMPTS
    gateway_max_inflight: int = DEFAULT_GATEWAY_MAX_INFLIGHT
    gateway_sticky_ttl_sec: int = DEFAULT_GATEWAY_STICKY_TTL_SEC
    gateway_soft_cooldown_sec: int = DEFAULT_GATEWAY_SOFT_COOLDOWN_SEC
    gateway_hard_cooldown_sec: int = DEFAULT_GATEWAY_HARD_COOLDOWN_SEC
    gateway_session_cooldown_sec: int = DEFAULT_GATEWAY_SESSION_COOLDOWN_SEC
    gateway_models_ttl_sec: int = DEFAULT_GATEWAY_MODELS_TTL_SEC
    repo_root: Path = REPO_ROOT
    migrations_dir: Path = PACKAGE_ROOT / 'migrations'
    # ── sidecar（切号 / 客户端探测 / 会话代理）──────────────
    sidecar_host: str = DEFAULT_SIDECAR_HOST
    sidecar_port: int = DEFAULT_SIDECAR_PORT
    sidecar_bin: Path | None = None
    sidecar_autostart: bool = True
    sidecar_connect_timeout_sec: float = DEFAULT_SIDECAR_CONNECT_TIMEOUT_SEC
    sidecar_read_timeout_sec: float = DEFAULT_SIDECAR_READ_TIMEOUT_SEC
    sidecar_health_attempts: int = DEFAULT_SIDECAR_HEALTH_ATTEMPTS
    switch_timeout_sec: float = DEFAULT_SWITCH_TIMEOUT_SEC
    switch_poll_sec: float = DEFAULT_SWITCH_POLL_SEC
    session_sync_timeout_sec: float = DEFAULT_SESSION_SYNC_TIMEOUT_SEC
    sidecar_token: str | None = None
    max_api_body_bytes: int = DEFAULT_MAX_API_BODY_BYTES
    max_gateway_body_bytes: int = DEFAULT_MAX_GATEWAY_BODY_BYTES
    jobs_retention_days: int = DEFAULT_JOBS_RETENTION_DAYS
    jobs_max_rows: int = DEFAULT_JOBS_MAX_ROWS
    api_key_ips_max_per_key: int = DEFAULT_API_KEY_IPS_MAX_PER_KEY
    #: 客户端日志根目录（`GET /api/rate-limits` 的日志扫描范围）。None = `~/.codebuddy/logs`；
    #: 测试注入临时目录，避免碰真实 home。
    client_logs_dir: Path | None = None

    # ── 派生路径 ──────────────────────────────────────────
    @property
    def db_path(self) -> Path:
        return Path(self.data_dir) / 'ofa.db'

    @property
    def web_dist(self) -> Path:
        """前端构建产物目录；存在时由主服务静态托管。"""
        if getattr(sys, 'frozen', False):
            bundled = Path(getattr(sys, '_MEIPASS', '')) / 'web' / 'dist'
            if bundled.is_dir():
                return bundled
        return Path(self.repo_root) / 'web' / 'dist'

    @property
    def sidecar_base_url(self) -> str:
        return f'http://{self.sidecar_host}:{self.sidecar_port}'

    @property
    def sidecar_binary(self) -> Path:
        """实际使用的 sidecar 可执行文件（OFA_SIDECAR_BIN 优先）。"""
        return Path(self.sidecar_bin) if self.sidecar_bin else default_sidecar_bin(self.repo_root)

    def ensure_dirs(self) -> None:
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)

    # ── 构造 ──────────────────────────────────────────────
    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        data_dir: str | Path | None = None,
    ) -> 'Settings':
        environ = os.environ if env is None else env
        raw_dir = str(data_dir) if data_dir is not None else (environ.get('OFA_DATA_DIR') or '').strip()
        resolved = Path(raw_dir).expanduser() if raw_dir else REPO_ROOT / 'data'
        token = (environ.get('OFA_ADMIN_TOKEN') or '').strip() or None
        return cls(
            data_dir=resolved.resolve(),
            host=(environ.get('OFA_HOST') or '').strip() or DEFAULT_HOST,
            port=_env_int(environ, 'OFA_PORT', DEFAULT_PORT),
            admin_token=token,
            login_flow_ttl_sec=_env_int(environ, 'OFA_LOGIN_FLOW_TTL', DEFAULT_LOGIN_FLOW_TTL_SEC),
            credits_cache_ttl_sec=_env_int(environ, 'OFA_CREDITS_TTL', DEFAULT_CREDITS_CACHE_TTL_SEC),
            gateway_connect_timeout_sec=_env_float(
                environ, 'OFA_GATEWAY_CONNECT_TIMEOUT', DEFAULT_GATEWAY_CONNECT_TIMEOUT_SEC
            ),
            gateway_read_timeout_sec=_env_float(
                environ, 'OFA_GATEWAY_READ_TIMEOUT', DEFAULT_GATEWAY_READ_TIMEOUT_SEC
            ),
            gateway_max_attempts=_env_int(environ, 'OFA_GATEWAY_MAX_ATTEMPTS', DEFAULT_GATEWAY_MAX_ATTEMPTS),
            gateway_max_inflight=_env_int(environ, 'OFA_GATEWAY_MAX_INFLIGHT', DEFAULT_GATEWAY_MAX_INFLIGHT),
            gateway_sticky_ttl_sec=_env_int(environ, 'OFA_GATEWAY_STICKY_TTL', DEFAULT_GATEWAY_STICKY_TTL_SEC),
            gateway_soft_cooldown_sec=_env_int(
                environ, 'OFA_GATEWAY_SOFT_COOLDOWN', DEFAULT_GATEWAY_SOFT_COOLDOWN_SEC
            ),
            gateway_hard_cooldown_sec=_env_int(
                environ, 'OFA_GATEWAY_HARD_COOLDOWN', DEFAULT_GATEWAY_HARD_COOLDOWN_SEC
            ),
            gateway_models_ttl_sec=_env_int(environ, 'OFA_GATEWAY_MODELS_TTL', DEFAULT_GATEWAY_MODELS_TTL_SEC),
            sidecar_host=(environ.get('OFA_SIDECAR_HOST') or '').strip() or DEFAULT_SIDECAR_HOST,
            sidecar_port=_env_int(environ, 'OFA_SIDECAR_PORT', DEFAULT_SIDECAR_PORT),
            sidecar_bin=_env_path(environ, 'OFA_SIDECAR_BIN'),
            sidecar_autostart=_env_bool(environ, 'OFA_SIDECAR_AUTOSTART', True),
            switch_timeout_sec=float(
                _env_int(environ, 'OFA_SWITCH_TIMEOUT', int(DEFAULT_SWITCH_TIMEOUT_SEC))
            ),
            session_sync_timeout_sec=float(
                _env_int(
                    environ,
                    'OFA_SESSION_SYNC_TIMEOUT',
                    int(DEFAULT_SESSION_SYNC_TIMEOUT_SEC),
                )
            ),
            # 外部 sidecar（AUTOSTART=false）用它做共享密钥；自动拉起时会生成新值
            sidecar_token=(environ.get('OFA_SIDECAR_TOKEN') or '').strip() or None,
            max_api_body_bytes=_env_int(
                environ, 'OFA_MAX_API_BODY_BYTES', DEFAULT_MAX_API_BODY_BYTES
            ),
            max_gateway_body_bytes=_env_int(
                environ, 'OFA_MAX_GATEWAY_BODY_BYTES', DEFAULT_MAX_GATEWAY_BODY_BYTES
            ),
            jobs_retention_days=_env_int(
                environ, 'OFA_JOBS_RETENTION_DAYS', DEFAULT_JOBS_RETENTION_DAYS
            ),
            jobs_max_rows=_env_int(environ, 'OFA_JOBS_MAX_ROWS', DEFAULT_JOBS_MAX_ROWS),
            api_key_ips_max_per_key=_env_int(
                environ, 'OFA_API_KEY_IPS_MAX_PER_KEY', DEFAULT_API_KEY_IPS_MAX_PER_KEY
            ),
            client_logs_dir=_env_path(environ, 'OFA_CLIENT_LOGS_DIR'),
        )


def _env_path(env: Mapping[str, str], key: str) -> Path | None:
    raw = (env.get(key) or '').strip()
    return Path(raw).expanduser() if raw else None
