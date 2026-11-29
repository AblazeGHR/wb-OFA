# API 契约（v1）

Base URL：`http://127.0.0.1:7870`

- 所有接口返回 JSON（文件下载除外）。
- 错误统一：`{"error":{"code":"...","message":"...","details":{}}}`，HTTP 状态码语义化（400/401/404/409/422/500/502/504）。
- 设置 `OFA_ADMIN_TOKEN` 后，`/api/*` 与 `/v1/*` 需要 `Authorization: Bearer <token>`；未设置时仅接受 loopback。
- 时间统一 ISO 8601 带时区；金额/积分用整数。

## 1. 通用对象

### Job

```json
{
  "id": "job_01H...",
  "type": "credits.refresh",
  "status": "queued|running|done|error|cancelled",
  "progress": 0,
  "total": 0,
  "message": "",
  "result": {},
  "error": null,
  "createdAt": "2026-11-25T22:00:00+08:00",
  "updatedAt": "2026-11-25T22:00:01+08:00"
}
```

### Account（永不含 token）

```json
{
  "id": "acc_01H...",
  "variant": "cn|ai",
  "nickname": "Ablaze",
  "uidMasked": "u***1234",
  "status": "active|expired|need_relogin|disabled",
  "tokenExpiresAt": "2026-12-01T00:00:00+08:00",
  "credits": {
    "remaining": 1234,
    "capacity": 2000,
    "soonestExpireAt": "2026-12-03T00:00:00+08:00",
    "updatedAt": "2026-11-25T21:59:00+08:00",
    "stale": false,
    "error": null,
    "packages": [
      {
        "remaining": 661.61,
        "capacity": 1000,
        "expireAt": "2026-11-28T13:18:49+08:00",
        "label": "版本基础用量",
        "status": 0,
        "used": 338.39,
        "expiringSoon": true,
        "expired": false
      }
    ]
  },
  "lastCheckinAt": "2026-11-25T09:00:00+08:00",
  "checkedInToday": true,
  "createdAt": "2026-11-20T10:00:00+08:00",
  "updatedAt": "2026-11-25T21:59:00+08:00"
}
```

`checkedInToday` = 本地 `lastCheckinAt` 是否属于今天；签到成功/「今日已签到」/上游探测确认都会回写 `lastCheckinAt`。

`credits` 允许为 `null`（从未查询）。`stale=true` 表示超过 5 分钟未刷新；UI 必须显示时间而不是转圈。

## 2. 账号与登录（M1）

### GET /api/system/autostart

当前用户级开机自启（Windows `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 的 `OFA` 值）：

```json
{"supported": true, "enabled": false, "detail": "未启用"}
```

`PUT /api/system/autostart` body `{"enabled": true}` 开启/关闭并返回最新状态；非 Windows `supported=false`，PUT 返回 422 `invalid_request`。开启会生成 `data/autostart.cmd` / `autostart.vbs`（隐藏窗口启动 `ofa serve`，日志写 `data/logs/autostart.log`），关闭只删注册表值、保留脚本。

### GET /api/health

```json
{"ok": true, "version": "0.1.0", "uptimeSec": 123, "sidecar": "down|ready"}
```

### GET /api/accounts

```json
{"accounts": [Account], "snapshotAt": "..."}
```

只读快照，不触发任何外部请求，必须 < 100ms。

### GET /api/accounts/{id}

返回单个 Account；不存在 404 `account_not_found`。

### PATCH /api/accounts/{id}

请求 `{"nickname": "新昵称"}`；去首尾空白后必须为 1..40 个字符，非法 422 `invalid_request`。
成功返回 Account，并写一条 `account.rename` 审计。

### DELETE /api/accounts/{id}

删除账号与其加密凭据；正在执行的任务返回 409 `account_busy`。

### GET /api/accounts/export?includeSecrets=false&confirm=false

```json
{"version": 1, "exportedAt": "...", "accounts": [{"variant": "cn", "uid": "u-...", "nickname": "...", "tokenExpiresAt": null, "secrets": {"access_token": "...", "refresh_token": "..."}}]}
```

- 默认只导元数据，不含 `secrets`；
- `includeSecrets=true` 必须同时 `confirm=true`，否则 400 `confirm_required`；
- **带 secrets 的导出等同明文密码**：只允许保存在本机，禁止上传/共享；
- 凭据不可解密或缺少 uid 的账号会被跳过（服务日志只记原因，不记 token）。

### POST /api/accounts/import

请求：

```json
{"accounts": [{"variant": "cn", "uid": "u-...", "nickname": "...", "tokenExpiresAt": null, "secrets": {"access_token": "..."}}], "dryRun": true, "overwrite": false}
```

- `dryRun` 默认 `true`（只预检不写库）；`overwrite=false` 时已存在账号返回 `skip`；
- 单次最多 500 个账号，超出 422 `invalid_request`；
- apply 走 `upsert_login`（写入加密凭据）；无 `secrets`/`accessToken` 的条目为 `invalid`
  （仅元数据导出不能用于恢复账号）；
- 响应 `{dryRun, overwrite, results:[{index,variant,uidMasked,status,reason,accountId}], summary:{create,update,skip,invalid}}`，
  `status ∈ create|update|skip|invalid`；不返回 token。

### GET /api/accounts/{id}/credits/history?days=30&limit=1000

```json
{
  "events": [{"at": "...", "delta": -10, "reason": "checkin", "remaining": 90}],
  "snapshots": [{"at": "...", "remaining": 90, "capacity": 200}],
  "summary": {"todayUsed": 10, "weekUsed": 30, "monthUsed": 60}
}
```

只读 `credit_events` / `credit_snapshots`；`days` 1..3650，`limit` 1..1000（默认 1000），
按时间倒序。`*Used` 只统计负 delta（消耗），窗口分别为今日 00:00、本周一 00:00、本月 1 日 00:00。

### POST /api/auth/login/start

请求：

```json
{"variant": "cn"}
```

响应：

```json
{
  "flowId": "flow_01H...",
  "variant": "cn",
  "qrImageDataUrl": "data:image/png;base64,...",
  "expiresAt": "2026-11-25T22:05:00+08:00",
  "pollIntervalMs": 1500
}
```

同一 variant 同时只允许一个活跃 flow；重复 start 返回已有 flow（200）而不是新建。

### GET /api/auth/login/{flowId}

```json
{
  "flowId": "flow_01H...",
  "status": "pending|scanned|confirmed|expired|error|cancelled",
  "account": Account,
  "error": null
}
```

`account` 仅在 `confirmed` 时出现。完成后 flow 保留 10 分钟供查询。

### POST /api/auth/login/{flowId}/cancel

取消 flow；已 confirmed 的返回 409。

### POST /api/accounts/{id}/credits/refresh

返回 `202 {"jobId":"..."}`；任务类型 `credits.refresh`。同一账号已有进行中的刷新时返回现有 jobId（200）。

### POST /api/accounts/credits/refresh

刷新全部账号，返回 `202 {"jobId":"..."}`；任务 `total` 为账号数。

### GET /api/jobs/{id}

返回 Job；不存在 404。

### GET /api/jobs?status=running&limit=20

返回 `{"jobs":[Job]}`；默认最近 20 条。

## 2.5 运营与设置（M2）

### GET /api/settings

```json
{
  "scheduler": {
    "checkin":   {"enabled": true,  "times": ["09:00"]},
    "keepalive": {"enabled": true,  "times": ["22:00"]},
    "active":    {"enabled": false, "times": ["10:00"]}
  },
  "credits": {"cacheTtlSec": 60, "staleSec": 300, "autoRefreshMinutes": 0},
  "autoRotate": {"enabled": false, "strategy": "soonest", "intervalMinutes": 30, "target": "cli", "switchWhenRunning": false}
}
```

`times` 为本地时间 `HH:MM` 字符串数组（排序去重，最多 6 个）。`autoRotate.strategy` 仅 `soonest|richest`，间隔 5..1440 分钟，`target` 当前仅 `cli`。`switchWhenRunning=false`（默认）时 CLI 有活跃会话就跳过本轮；设为 `true` 时照常写新账号但不杀进程、不重启，当前会话继续持旧 token，新开会话生效。

`credits.autoRefreshMinutes` 为自动刷新全部 active 账号积分的间隔（整数分钟，0..1440）：
`0` 表示关闭（默认）。开启后调度器每隔 N 分钟提交一次 `credits.refresh` 任务
（`force=True, reason=auto`）；首次在启动/热更新/改周期后等一个完整间隔才执行，
手动全量刷新正在跑时本轮直接跳过（共用 dedupe key `credits.refresh:all`，不排队）。

### PUT /api/settings

请求为上述结构的部分补丁（只传要改的段/字段），返回完整结构；非法值 422 `invalid_request`，不落库。

### POST /api/accounts/{id}/checkin

`202 {"jobId":"..."}`；同账号已有任务时 `200` 复用同一 jobId。无请求体。

### POST /api/accounts/checkin

全账号签到，`202 {"jobId":"..."}`，`total` 为账号数；重复提交 `200`。

### GET /api/checkin/logs?accountId=&limit=50

```json
{"logs":[{"id":1,"accountId":"acc_...","kind":"checkin","status":"ok","message":"","createdAt":"..."}]}
```

`limit` 1..500，默认 50；当前只支持账号筛选，无分页游标与 kind 筛选。

### GET /api/checkin/status?probe=false

```json
{
  "accounts": [
    {
      "accountId": "acc_...",
      "variant": "cn",
      "checkedInToday": true,
      "supported": true,
      "source": "upstream",
      "message": ""
    }
  ],
  "probedAt": "2026-11-26T15:30:00+08:00"
}
```

`probe=true` 时并发查询每个国内版账号的上游签到状态（只读，不发签到），并把「今日已签到」回写本地；国际版 `supported=false`，UI 不得显示成“未签到”。不传 `probe` 只读本地，零上游请求。

### 自动轮换（M2）

- `POST /api/rotate/run-now` → `202 {jobId}`（不受 `enabled` 限制；重复提交 200 同 jobId）
- `GET /api/rotate/status` → `{enabled,strategy,lastRunAt,lastResult,nextRunAt}`

轮换只作用于 CodeBuddy CLI：积分核对 → CLI 会话检测（运行中则 skipped，不杀进程）→ sidecar 切号 → 记 `checkin_logs(kind=rotate)`。无候选时不写日志，只在 job 结果返回 `no_candidate`。

## 3. 切换与会话（M2，sidecar）

### POST /api/switch

```json
{"target": "workbuddy|ide|cli|vscode|jetbrains|all", "accountId": "acc_...", "options": {"copySessions": false, "restart": true}}
```

返回 `202 {"jobId":"..."}`，类型 `switch.run`。同一时刻只允许一个切换任务，冲突 409 `switch_in_progress`。

### GET /api/clients

返回各客户端探测结果：

```json
{"clients":[{"target":"workbuddy","installed":true,"running":false,"accountId":"acc_...","accountIds":["acc_..."],"version":"5.5.3"}]}
```

新 sidecar 会在每个 client 上带 `accounts:[{variant,uidHash}]`（`uidHash=sha256("{variant}:{uid}")`）。
主服务用账号库的 `uid_hash` 映射成本地 account id，输出 `accountIds`（去重、按 sidecar 顺序），
`accountId` 取第一个匹配、无匹配为 `null`；**`uidHash` 与 `accounts` 绝不透传给浏览器**。
旧 sidecar 没有 `accounts` 字段时保持原样（不添加 `accountIds`）。

### 会话（M2）

- `GET /api/sessions?client=workbuddy|ide|vscode&accountId=&roots=` → `{sessions:[{id,title,updatedAt,messageCount,bytes,workspace}], source, skipped?}`；uid/variant 由主服务从凭据与账号行补齐，`ide/vscode` 缺 uid 返回 422。
- `GET /api/sessions/{client}/{sessionId}?accountId=` → 详情（标题、首条用户消息摘要、消息数）；不存在 404 `session_not_found`。
- `POST /api/sessions/copy` → `202 {jobId}`，body `{client, fromAccountId, toAccountId, sessionIds:[], options:{restart}}`；job 结果含每会话 `{sourceId,newId,status,error?,workspace}` 与 `linkSuggestion {client,sourceAccountId,sourceSessionId,copies:[{accountId,sessionId,updatedAt}]}`。源会话不变，目标生成新 id，重复请求幂等返回 already。
- 关联持久化与增量同步：
  - `POST /api/session-links` `{client, sourceAccountId, sourceSessionId, title?, copies:[{accountId, sessionId, baselineHash?}]}` → 组对象；同源同客户端幂等（标题更新、副本合并）。
  - `GET /api/session-links?client=` → `{links:[{id,client,sourceAccountId,sourceSessionId,title,baselineHash,createdAt,updatedAt,copies:[...]}]}`
  - `DELETE /api/session-links/{id}` → 只删关联，不删会话
  - `POST /api/session-links/{id}/sync` `{overwrite=false, targetAccountId?}` → 每副本 `{status,appended,overwritten,conflict?,newBaselineHash,error?}`；同步为同步 HTTP（单副本 60s 超时），成功回写 baseline。
  - 复制任务完成且 sidecar 回执带 `linkSuggestion` 时自动建组，job 结果附 `links`。
- `client` 取值 `workbuddy|ide|vscode`；`ide/vscode` 必须能从凭据解出 uid，否则 422。

## 4. 网关（M3）

- `POST /v1/chat/completions`
- `POST /v1/responses`
- `POST /v1/messages`
- `POST /v1/messages/count_tokens`
- `GET /v1/models`

OpenAI/Anthropic 兼容；流式必须真正透传，不做“先缓冲再回放”。错误体保持协议原生格式。

管理侧（均需管理端鉴权；响应永不包含 key_hash 或明文，创建/轮换除外）：

- `GET /api/keys?limit=50` → `{keys:[{id,name,prefix,variantLimit,expiresAt,maxIps,ipAllowlist,modelAllowlist,tokenQuota,tokensUsed,remainingQuota,disabled,ipCount,createdAt,lastUsedAt}], snapshotAt}`
- `POST /api/keys` → `201 {key: KeyView, secret: "sk-ofa-..."}`（明文只此一次）
- `GET /api/keys/{id}` / `PATCH /api/keys/{id}` / `DELETE /api/keys/{id}`；PATCH 可改 name、expiresAt、maxIps、ipAllowlist、modelAllowlist、tokenQuota、variantLimit、disabled，`null`/`[]` 清空，密钥材料字段一律 422
- `POST /api/keys/{id}/rotate` → `{key: KeyView, secret}`（旧明文立即失效）
- `GET /api/keys/{id}/usage?days=30` → `{key,days,from,to,totals,lifetime,daily:[...],ips:[...],topModels:[...]}`，不含 hash/明文/正文
- `GET /api/logs?limit=50&cursor=&keyId=&model=&status=&protocol=` → `{logs:[{id,ts,keyId,keyName,keyPrefix,accountId,protocol,model,statusCode,firstTokenMs,totalMs,promptTokens,completionTokens,credit,cacheHit,clientIp,errorCode}], nextCursor}`；`status` 支持 `401` 或 `4xx` 区间
- `GET /api/stats/overview` → `{today,last7Days,generatedAt}`，每窗口含 `requests,tokensIn,tokensOut,tokens,credits,logRequests,errors,errorRate,firstTokenMs{p50,p95,max,count}`
- `GET /api/stats/daily?days=14` / `hourly?hours=24` → `{days|hours:[{day|hour,requests,tokensIn,tokensOut,tokens,credits}], from,to}`
- `GET /api/gateway/settings` → `{modelAliases:{...}, logRetentionDays, limits:{maxAliases, logRetentionDays:{min,max}}}`；`PUT /api/gateway/settings` 接受部分补丁（只这两个键），非法值 422，变更写审计
- `GET /api/stats/models` / `GET /api/stats/keys`
- `GET /api/models?refresh=false` → `{models:[{id,displayName,contextWindow,maxOutput,capabilities,multiplier:null,observedCreditsPerRequest,source}], source, fetchedAt}`
- `POST /api/playground/chat` → 与 `/v1/chat/completions` 同 body，管理员本地调试；不建 key、不计配额
- `GET /api/rate-limits` → `{scannedAt,source:"gateway"|"gateway+logs",accounts:[{accountId,limited:[{model,resetAt,firstSeenAt,hitCount}]}]}`；`resetAt`/`firstSeenAt` 为 **epoch 毫秒**，`resetAt=0` 表示客户端日志没有官方重置时刻（未知，不是「立即重置」）；只含 `resetAt>now` 或 `resetAt=0` 且 `firstSeenAt` 在 6 小时内的条目，账号按 `accountId` 升序、账号内按 `resetAt` 升序，无事件时 `accounts: []`

模型限额口径（`GET /api/rate-limits`）：

- 网关来源：统计**经本网关转发**时上游返回的 429 / `soft_rate`，且必须能归因到具体模型；无 `model` 的软限流只冷却账号，不入台账。
- 日志来源：只读扫描 `~/.codebuddy/logs` 最近 2 天的 `*.log`，把 CodeBuddy CLI 直连上游撞到的 `quota_token_limit` / 429 补进台账。只用 `AuthDoInitProbe ... uid=` 归因到 OFA 账号；未知 uid / 解密失败丢弃，不猜。扫描缓存 30 秒，不写文件。
- 合并：按 (账号, 模型) 去重，**网关优先**；日志扫描返回条目时 `source="gateway+logs"`，否则 `"gateway"`。
- 同一 (账号, 模型) 多次命中：`resetAt` 取最大、`firstSeenAt` 取最小、`hitCount` 累加；`resetAt=0` 的条目从 `firstSeenAt` 起保留 6 小时。
- 不持久化：只在内存，进程重启即清，与 pool 冷却一致。

`multiplier` 无真源时恒为 `null`，只提供实测 `observedCreditsPerRequest`，不编造。

口径：`overview.requests` 来自 `usage_daily`，包含被拒请求（401/403/429 前置拒绝现在也会入账）；成功率请用 `logRequests` 与 `errors` 计算，不要用 `requests`。前置拒绝的 `keyId` 为 `null`，落在“未归属”桶。

## 4.5 本机 Token 统计（P1）

只读扫描本机会话，不写客户端；缓存不含 prompt、正文、完整路径。

- `GET /api/token-stats/overview?days=30` → 总量、构成（input/output/cacheRead/cacheWrite）、按来源/模型/项目 Top
- `GET /api/token-stats/daily?days=30` → 日序列（补零）
- `GET /api/token-stats/sessions?limit=50` / `projects?limit=20`
- `GET /api/token-stats/status` → `{ready,scanning,files,cache,lastScan,sources[]}`
- `POST /api/token-stats/refresh` → `202 {jobId}`

数据源：CodeBuddy CLI（`~/.codebuddy/projects`）、WorkBuddy 国内/国际（`~/.workbuddy*`）、CodeBuddy IDE / VS Code 插件 history。`subagents/` 与整文件重复副本跳过；增量按 mtime+size+offset。

## 5. CLI（与 REST 同能力）

```
ofa status
ofa accounts list [--json]
ofa accounts login --variant cn|ai [--no-open]
ofa accounts remove <id>
ofa accounts rename <id> <name>
ofa accounts credits <id|all>
ofa accounts checkin [<id>|all]          # 仅签到；活跃上报只在调度器内部（默认关闭）
ofa accounts export --out <path> [--with-secrets --confirm]
ofa accounts import --file <path> [--apply]
ofa keys list|create --name <name>|delete <id>
ofa gateway status
ofa switch <target> <accountId> [--copy-sessions] [--no-restart]
ofa clients
ofa keys list|create|delete
ofa gateway status
ofa serve [--port 7870]
```

CLI 输出默认人类可读；`--json` 输出机器可读。退出码：0 成功、1 参数/操作错误、2 部分成功。

## 6. sidecar 内部契约（127.0.0.1:7871）

仅主服务调用，不对外暴露。

- `GET /health` → `{"ok":true,"coreVersion":"..."}`
- `GET /clients` → 客户端探测
- `POST /switch` → `{"jobId"}`；请求体含 account payload（token 由主服务解密后传入，sidecar 不落盘）
- `GET /jobs/{id}`
- `POST /sessions/copy`、`GET /sessions`、`GET /session-links`（M2）

sidecar 不持久化账号库；重启后无状态。

## 7. 错误码表

| code | 含义 |
|---|---|
| invalid_request | 参数缺失/非法 |
| unauthorized | token 错误或缺失 |
| account_not_found | 账号不存在 |
| flow_not_found / flow_expired | 登录流程不存在/过期 |
| account_busy | 账号有进行中的任务 |
| switch_in_progress | 已有切换任务 |
| upstream_timeout | 上游超时 |
| upstream_error | 上游返回错误 |
| sidecar_unavailable | sidecar 未运行/崩溃 |
| not_supported | 平台或客户端不支持 |
