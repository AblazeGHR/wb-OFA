"""Pydantic 模型，字段名与 docs/API_CONTRACT.md 逐字对齐（camelCase）。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

Variant = Literal['cn', 'ai']
AccountStatus = Literal['active', 'expired', 'need_relogin', 'disabled']
FlowStatus = Literal['pending', 'scanned', 'confirmed', 'expired', 'error', 'cancelled']
JobStatus = Literal['queued', 'running', 'done', 'error', 'cancelled']


class CreditPackage(BaseModel):
    """单个积分包（只含 remaining>0 的包，供账号卡复刻）。"""

    remaining: int | float
    capacity: int | float
    expireAt: str | None = None
    label: str = '积分包'
    status: int | float | str = 'unknown'
    used: int | float = 0
    expiringSoon: bool = False
    expired: bool = False


class Credits(BaseModel):
    remaining: int | float | None = None
    capacity: int | float | None = None
    soonestExpireAt: str | None = None
    packages: list[CreditPackage] = Field(default_factory=list)
    updatedAt: str | None = None
    stale: bool = False
    error: str | None = None


class Account(BaseModel):
    """对外账号视图：永不含 token / 完整 uid。"""

    id: str
    variant: Variant
    nickname: str = ''
    uidMasked: str = ''
    status: AccountStatus = 'active'
    tokenExpiresAt: str | None = None
    credits: Credits | None = None
    lastCheckinAt: str | None = None
    checkedInToday: bool = False
    createdAt: str
    updatedAt: str


class AccountsResponse(BaseModel):
    accounts: list[Account]
    snapshotAt: str


class Job(BaseModel):
    id: str
    type: str
    status: JobStatus
    progress: int = 0
    total: int = 0
    message: str = ''
    result: dict[str, Any] = Field(default_factory=dict)
    error: dict[str, Any] | None = None
    createdAt: str
    updatedAt: str


class JobsResponse(BaseModel):
    jobs: list[Job]


class JobAccepted(BaseModel):
    jobId: str


class Health(BaseModel):
    ok: bool
    version: str
    uptimeSec: int
    sidecar: Literal['down', 'ready'] = 'down'


class LoginStartRequest(BaseModel):
    variant: Variant
    # 附加字段（不是契约字段）：CLI 需要 authUrl 才能打开浏览器 / 打印链接。
    # 默认 False，保证契约响应逐字一致。
    includeAuthUrl: bool = False

    model_config = ConfigDict(extra='ignore')


class LoginStartResponse(BaseModel):
    flowId: str
    variant: Variant
    qrImageDataUrl: str
    expiresAt: str
    pollIntervalMs: int
    authUrl: str | None = None


class LoginFlowResponse(BaseModel):
    flowId: str
    status: FlowStatus
    account: Account | None = None
    error: str | None = None


class DeleteAccountResponse(BaseModel):
    deleted: bool
    id: str


class AccountRenameRequest(BaseModel):
    nickname: str


class AccountsImportRequest(BaseModel):
    """导入请求：`dryRun` 默认 true；单次最多 500 条（在路由里校验）。"""

    accounts: list[Any] = Field(default_factory=list)
    dryRun: bool = True
    overwrite: bool = False


class TokenAccountRequest(BaseModel):
    """官方 CODEBUDDY_AUTH_TOKEN（JWT）导入为账号；variant 缺省由 iss 推断。"""

    token: str = Field(min_length=10)
    variant: str | None = None
    nickname: str | None = None


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorBody(BaseModel):
    error: ErrorDetail


class CheckinLog(BaseModel):
    """签到/保活/活跃上报的一条留痕（checkin_logs）。"""

    id: int
    accountId: str
    kind: str
    status: str
    message: str = ''
    createdAt: str


class CheckinLogsResponse(BaseModel):
    logs: list[CheckinLog]


class CheckinStatusEntry(BaseModel):
    """单个账号的今日签到状态（本地缓存或上游探测）。"""

    accountId: str
    variant: Variant
    checkedInToday: bool = False
    supported: bool = True
    source: Literal['local', 'upstream'] = 'local'
    message: str = ''


class CheckinStatusResponse(BaseModel):
    accounts: list[CheckinStatusEntry]
    probedAt: str | None = None


class SchedulerTaskSettings(BaseModel):
    enabled: bool
    times: list[str]


class SchedulerSettings(BaseModel):
    checkin: SchedulerTaskSettings
    keepalive: SchedulerTaskSettings
    active: SchedulerTaskSettings


class CreditsSettings(BaseModel):
    cacheTtlSec: int
    staleSec: int
    autoRefreshMinutes: int = 0


class AutoRotateSettings(BaseModel):
    enabled: bool
    strategy: Literal['soonest', 'richest']
    intervalMinutes: int
    target: Literal['cli']
    switchWhenRunning: bool = False


class AutostartStatus(BaseModel):
    """GET/PUT /api/system/autostart。"""

    supported: bool
    enabled: bool
    detail: str = ''


class AutostartRequest(BaseModel):
    enabled: StrictBool


class AppSettings(BaseModel):
    """GET/PUT /api/settings：调度 / 积分 / 自动轮换三组键。"""

    scheduler: SchedulerSettings
    credits: CreditsSettings
    autoRotate: AutoRotateSettings


class RotateStatus(BaseModel):
    """GET /api/rotate/status。"""

    enabled: bool
    strategy: str
    lastRunAt: str | None = None
    lastResult: dict[str, Any] | None = None
    nextRunAt: str | None = None


class SwitchOptions(BaseModel):
    copySessions: bool = False
    restart: bool = True


SwitchTarget = Literal['workbuddy', 'ide', 'cli', 'vscode', 'jetbrains', 'all']


class SwitchRequest(BaseModel):
    target: SwitchTarget
    accountId: str
    options: SwitchOptions = Field(default_factory=SwitchOptions)


ClientTarget = Literal['workbuddy', 'ide', 'cli', 'vscode', 'jetbrains']


class ClientLogoutRequest(BaseModel):
    target: ClientTarget
    variant: Variant | None = None


class ClientLogoutResponse(BaseModel):
    """`POST /api/clients/logout`：原样透传 sidecar 的结果（额外字段保留）。"""

    model_config = ConfigDict(extra='allow')

    ok: bool
    target: str
    variant: str | None = None
    cleared: Any = None
    message: str = ''


class SingleClientResponse(BaseModel):
    """`GET /api/clients/{target}`：原样透传 sidecar 的单个 ClientProbe。"""

    client: dict[str, Any]


class ClientsResponse(BaseModel):
    """`/api/clients`：透传 sidecar 的客户端探测结果 + 主服务侧的 sidecar 状态。"""

    clients: list[dict[str, Any]]
    probedAt: str | None = None
    sidecar: Literal['down', 'ready'] = 'down'


SessionsClient = Literal['workbuddy', 'ide', 'vscode']


class SessionsCopyOptions(BaseModel):
    restart: bool = True


class SessionsCopyRequest(BaseModel):
    fromAccountId: str
    toAccountId: str
    client: SessionsClient
    sessionIds: list[str] = Field(default_factory=list)
    options: SessionsCopyOptions = Field(default_factory=SessionsCopyOptions)
    roots: list[str] = Field(default_factory=list)


class SessionLinkCopyInput(BaseModel):
    accountId: str
    sessionId: str
    baselineHash: str | None = None


class SessionLinkCreateRequest(BaseModel):
    client: str
    sourceAccountId: str
    sourceSessionId: str
    title: str | None = None
    copies: list[SessionLinkCopyInput] = Field(default_factory=list)


class SessionLinkSyncRequest(BaseModel):
    overwrite: bool = False
    targetAccountId: str | None = None


class SessionLinkCopy(BaseModel):
    accountId: str
    sessionId: str
    baselineHash: str | None = None
    status: str = 'pending'
    updatedAt: str


class SessionLink(BaseModel):
    id: str
    client: str
    sourceAccountId: str
    sourceSessionId: str
    title: str = ''
    baselineHash: str | None = None
    createdAt: str
    updatedAt: str
    copies: list[SessionLinkCopy] = Field(default_factory=list)


class SessionLinksResponse(BaseModel):
    links: list[SessionLink]


class SessionLinkSyncCopyResult(BaseModel):
    accountId: str
    sessionId: str
    status: str
    appended: int = 0
    overwritten: bool = False
    conflict: dict[str, Any] | None = None
    newBaselineHash: str | None = None
    targetAhead: bool = False
    error: dict[str, Any] | None = None


class SessionLinkSyncResponse(BaseModel):
    linkId: str
    ok: bool
    failed: int = 0
    results: list[SessionLinkSyncCopyResult] = Field(default_factory=list)


class DeleteSessionLinkResponse(BaseModel):
    deleted: bool
    id: str
