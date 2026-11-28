# ofa-sidecar（Rust）

OFA 的**本机切号 sidecar**：一个只绑 `127.0.0.1:7871` 的内部 HTTP 服务，负责
「写客户端登录态 / 关重启客户端进程 / 探测客户端安装与运行状态」这类平台相关动作。
主服务（FastAPI，`127.0.0.1:7870`）独占 SQLite 与账号库，sidecar **无状态**：不落盘账号、
不读也不写 `~/.wb-switch/accounts.json`，重启后任务列表清空。

- 架构定位：[docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) §2、§4、§6
- 内部契约：[docs/API_CONTRACT.md](../docs/API_CONTRACT.md) §6、§7
- 复用的上游核心：`workbuddy-switch/crates/wb-switch-core`（MIT），path 依赖

## 1. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | `{"ok":true,"coreVersion":"0.1.57"}` |
| GET | `/clients` | 五端探测：`{"clients":[...],"probedAt":"..."}`（含 `accounts` 当前账号指纹） |
| GET | `/clients/{target}` | 单端探测：返回 `/clients.clients[i]` 的同形对象（首屏逐端刷新用） |
| POST | `/switch` | `202 {"jobId":"job_..."}`；冲突 `409 switch_in_progress` |
| GET | `/jobs/{id}` | 任务进度/结果；不存在 `404 job_not_found` |
| GET | `/sessions` | 会话枚举（`client=workbuddy\|ide`） |
| POST | `/sessions/copy` | `202 {"jobId"}`（`type=session.copy`）；与切号共用一把闸门 |
| GET | `/sessions/{client}/{id}` | 会话详情（标题 / 首条用户消息摘要 / 消息数） |
| POST | `/sessions/sync` | 关联同步原语（同步返回判定结果；与切号共用闸门） |
| POST | `/logout` | 退出某一客户端的本机登录态（只清凭据，不删 OFA 账号） |

**可选鉴权**：设置 `OFA_SIDECAR_TOKEN` 后，除 `GET /health` 外所有端点要求
`X-OFA-Sidecar-Token: <token>`（恒时比较）；未设置时保持本地开发行为，启动日志打 warning。
错误码 `unauthorized`（401）。

错误统一为 `{"error":{"code","message","details"}}`（错误码见契约 §7；本服务额外使用
`client_running`、`client_not_installed`、`client_state_error`、`process_error`、`io_error`、
`logout_failed`）。

`POST /switch` 请求体（token 由主服务解密后传入，只在 sidecar 内存里存在）：

```jsonc
{
  "target": "workbuddy|ide|cli|vscode|jetbrains|all",
  "account": {
    "id": "acc_01H...",
    "variant": "cn|ai",
    "nickname": "Ablaze",
    "accessToken": "...",
    "refreshToken": "...",
    "expiresAt": 1800000000000,           // 毫秒；也接受秒 / RFC3339 字符串
    "raw": { "account": { "uid": "..." }, "auth": { "domain": "...", "accessToken": "..." } }
  },
  "options": { "restart": true }
}
```

`raw` 是客户端原始登录态 JSON：`account.uid` 会写进客户端登录文件，
`auth.domain` 决定写回的站点域（缺省取档位默认域）。

`GET /clients` 每个条目：

```jsonc
{
  "target": "workbuddy|ide|cli|vscode|jetbrains",
  "installed": true,
  "running": false,
  "runningKnown": true,      // false = 当前平台无法探测运行态（此时 running 只代表未知）
  "accountId": null,         // 兼容字段，恒为 null（客户端本地只有自己的 uid）
  "accounts": [              // 客户端本地已登录账号的指纹；未启用鉴权时恒为空数组
    { "variant": "cn", "uidHash": "bda1b7b1…" }
  ],
  "version": "5.5.3",        // 能便宜拿到才给（见 §2 版本来源）
  "supported": true,         // 当前平台是否支持对该端切号
  "detail": { /* 分档位 / 分产品的明细 */ }
}
```

### 1.1 退出登录（`POST /logout`）

只清**本机客户端**的登录态（不删 OFA 账号、不碰其它账号的凭据），需要与 `/clients` 相同的
sidecar token 鉴权：

```jsonc
// 请求
{"target": "workbuddy|ide|cli|vscode|jetbrains", "variant": "cn|ai"}   // variant：workbuddy/ide 必填
// 200
{"ok": true, "target": "workbuddy", "variant": "cn", "cleared": true, "message": "已退出 WorkBuddy 登录"}
```

| target | 清理动作 | 运行中 |
|---|---|---|
| `workbuddy` | 删除对应档位的登录文件（`auth_file::auth_file_path`）；另一档不动 | 该档位进程在跑 → `409 client_running` |
| `ide` | 从对应档位的 `state.vscdb` 删除 `secret://{extensionId, key}` 行；其它行/另一档 secret 保留 | 对应 IDE 在跑 → 409 |
| `cli` | 删除 `~/.codebuddy/settings.json` 的 `env.CODEBUDDY_AUTH_TOKEN`，其它键（含 region/baseUrl）保留；临时文件 + rename | 不拦（只影响下次启动） |
| `vscode` | 删除 `%APPDATA%\Code\User\globalStorage\state.vscdb` 里的插件 secret 行 | VS Code 在跑 → 409 |
| `jetbrains` | 逐个子目录删除 `options/secret-storage.xml` 里的会话 key，其它 `<Entry>` 保留；先算好全部改写内容再逐个原子写，任一失败回滚已写的 | 任一目标 IDE 在跑 → 409 |

语义：

- **幂等**：本来就没登录（文件/DB/行/key 不存在）也返回 `cleared: true`，只是 message 变成
  「…本就未登录」；
- **不读 token 明文**：SQLite 只按 key `DELETE`，XML 只按 key 过滤；CLI 需要读整个 settings
  才能保留其它键，但绝不打印；错误体与日志都不含 token / uid（路径由统一脱敏替换成 `<path>`）；
- 参数错误 `400 invalid_request`（未知 target、`target=all`、缺/非法 variant）；
  IO / SQLite / 文件被占用 `500 logout_failed`；客户端运行中 `409 client_running`
  （message 含「请先退出应用」）。
- 与切号/会话任务**不共用闸门**：调用方应在没有进行中任务时调用（见 §7 缺口）。

### 1.2 单端探测（`GET /clients/{target}`）

`target` ∈ `workbuddy|ide|cli|vscode|jetbrains`，响应就是 `/clients` 里对应条目**同形的单个对象**
（含 `accounts`，鉴权规则也与 `/clients` 一致）：

```jsonc
// GET /clients/ide
{"target":"ide","installed":true,"running":false,"runningKnown":true,
 "accountId":null,"accounts":[],"version":"1.2.0","supported":true,
 "detail":{ /* 与 /clients 中 ide 条目完全一致 */ }}
```

- 每个请求**只探一端**：首屏可以逐端刷新，不被最慢的一端（通常是 JetBrains/VS Code 的进程扫描）
  拖住；不做全量缓存、不做节流，sidecar 仍然无状态。
- 未知 target（含 `all`）→ `400 invalid_request`；探测实现 panic → 200 + `runningKnown:false`
  的 unavailable 条目（与 `/clients` 的降级一致），不会变成 500。
- `GET /clients` 行为不变（仍是并行探五端 + `probedAt`）。

### 1.3 当前账号指纹（`accounts`）

前端要在账号卡上给「当前启用端」打绿勾，需要把客户端里登录的 uid 对上 OFA 账号。
客户端只暴露自己的 uid，所以 sidecar 返回**指纹**而不是 uid：

```text
uidHash = sha256("<variant>:<uid>") 的小写 hex
```

**算法必须与主服务 `accounts.uid_hash` 完全一致**（`server/ofa/accounts/store.py`：
`sha256(f'{variant}:{uid}')`），否则前端一个都匹配不上。明文 uid 只在 sidecar 内存里参与
哈希，**绝不返回、绝不落日志**（`detail.variants[].uidMasked` 保持原样）。

只在**启用 `OFA_SIDECAR_TOKEN` 鉴权**（请求已通过 `X-OFA-Sidecar-Token`）时填充；
未启用时 `accounts` 恒为 `[]`——否则本机任何进程都能把「账号 → 客户端」的映射读走。

各端判定依据：

| target | 来源 | variant 判定 | 说明 |
|---|---|---|---|
| `workbuddy` | 两个登录态文件（cn / ai）里的 `account.uid`，要求 `auth.accessToken` 非空 | 文件本身 | 两档各自登录时各一条，最多两条 |
| `cli` | `~/.codebuddy/settings.json` 的 `env.CODEBUDDY_AUTH_TOKEN`（JWT） | payload `iss` 含 `codebuddy.cn` → `cn`，含 `workbuddy.ai` → `ai` | **不验签**，只解第二段（base64url）；解不开 / 缺 `sub` / 域不认识 → 空 |
| `ide` | 会话树 `<数据根>/<uid>/CodeBuddyIDE/<uid>/history`（按目录 mtime 取最近活跃的一个 uid） | 唯一「已登录」档位 → 唯一「运行中」档位 → 唯一「已安装」档位；不唯一 → 空 | 两个 IDE 共用一棵会话树，档位只在加密 secret 里，不解密就只能按上述顺序推 |
| `vscode` | 会话树 `<数据根>/<uid>/VSCode/<uid>/history`（同一套 mtime 规则） | 插件缓存（`state.vscdb` 的 `Tencent-Cloud.coding-copilot`，**非密**）里只出现 `workbuddy.ai` → `ai`；只出现 `codebuddy.cn` → `cn`；都出现/都没有 → 空 | CN 与国际版共用同一 extension id 与 secret key；插件未登录时不返回 |
| `jetbrains` | 无便宜来源 | — | 恒为 `[]`（不猜） |

已知局限：`ide` 两档同时登录且都在运行时无法区分（返回空）；`vscode` 的缓存域名是
启发式（插件更新后字段名可能变化，最坏情况是返回空）；`cli` 的 JWT `iss` 格式若变化同样
退化为空。以上都只影响绿勾，不影响切号与会话功能。

## 2. 支持的 target（Windows 全绿）

| target | 状态 | 写入位置 | 实现要点 |
|---|---|---|---|
| `workbuddy` | ✅ 跨平台 | `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop{,-ai}.info` | core `auth_file` + `process` |
| `ide` | ✅ Windows | `%APPDATA%\CodeBuddy CN\|CodeBuddy\User\globalStorage\state.vscdb` | Chromium Safe Storage（Local State + DPAPI + AES-256-GCM `v10`） |
| `cli` | ✅ Windows | `~/.codebuddy/settings.json` 的 `env.CODEBUDDY_AUTH_TOKEN` | 同上游 settings-env 格式 |
| `vscode` | ✅ Windows | `%APPDATA%\Code\User\globalStorage\state.vscdb` | 同上 + 关闭前采集窗口快照后重开 |
| `jetbrains` | ✅ Windows | `%APPDATA%\JetBrains\<产品><版本>\options\secret-storage.xml` | 一次写所有装了插件的 IDE |
| `all` | ✅ Windows | 依次扇出上面五端 | 任一失败继续其余，聚合每端结果 |

档位映射：

- `ide`：`variant=cn` → 写 CN IDE（secret key `planning-genie.new.accessTokencn`）；
  `variant=ai` → 写国际版 IDE（`planning-genie.new.accessToken`）。
  档位与已安装的 IDE 不一致时返回 `client_not_installed` 并提示。
- `vscode` / `jetbrains` / `cli`：单一目标，档位只影响载荷里的 `domain` 与站点标记。

`target=all` 的返回（任务本身仍然是 `done`，每端成败在 `results[]`）：

```jsonc
{
  "ok": false,               // 五端全部 done 才为 true
  "target": "all",
  "doneCount": 4,
  "totalCount": 5,
  "restartRequired": true,
  "results": [
    {"target": "workbuddy", "status": "done",  "restartRequired": true, "result": { /* 该端结果 */ }},
    {"target": "jetbrains", "status": "error", "restartRequired": false,
     "error": {"code": "client_not_installed", "message": "...", "details": {}}}
  ]
}
```

`status` 取值：`done` / `error` / `skipped`（当前平台未实现）。
**不做跨端回滚**：成功端保持成功，失败端各自回滚自己那一份写入。

版本来源（`/clients`）：

- JetBrains：配置目录名后缀（`IntelliJIdea2025.3` → `2025.3`），`versionSource: "config-dir-name"`；
- WorkBuddy / IDE / VS Code：读 Electron 安装根的 `resources/app/package.json#version`
  （候选目录来自 `%LOCALAPPDATA%` / `%PROGRAMFILES%` 等环境变量），`versionSource: "package.json"`；
- CodeBuddy CLI：本地没有便宜的版本清单，`version: null`、`versionSource: "unknown"`（不猜）。

## 2.5 会话（WorkBuddy / CodeBuddy IDE / VS Code 插件）与关联同步

### 存储格式结论（调研自 `wb-switch-core`，只读）

**WorkBuddy 桌面端**（数据根 = `~/.workbuddy{,-ai}`）：

1. 元数据 `workbuddy.db` → `sessions` 表：`id`（带连字符 UUID）、`user_id`（**归属账号 uid**）、
   `cwd`、`title`、`custom_title`、`created_at`、`updated_at`、`deleted_at`、`is_playground`。
   旧版客户端可能缺 `custom_title` / `is_playground`，按列存在性降级。
2. 正文 `projects/<工作区目录>/<会话 id>.jsonl`：每行一条消息，行内含 `sessionId`；
   工作区目录名由客户端按 `cwd` 推导，复制时沿用源目录名。
3. 云端映射 `edge-sync-mapping-v{N}.db`：**本服务不写**（预写会让客户端判定「已迁移」而跳过上传）。

**CodeBuddy IDE 与 VS Code CodeBuddy 插件**（同一数据根 `%LOCALAPPDATA%\CodeBuddyExtension\Data`，
两者**同构**，只差客户端段目录名：IDE = `CodeBuddyIDE`，插件 = `VSCode`；IDE 的国内版/国际版共用一棵树）：

```text
<数据根>/<uid>/<CodeBuddyIDE|VSCode>/<uid>/history/<工作区目录名>/
    index.json                    # {"conversations":[{id,name,type,createdAt,lastMessageAt}],"current":id}
    <会话 id(32hex)>/
        index.json                # {"messages":[{id,type,role,isComplete}],"requests":[...]}
        messages/<消息 id>.json    # {"role","message":"<字符串化 JSON>","id","extra","createdAt"}
```

归属判定只看路径里的 `<uid>` 段；会话 id 是 32 位小写 hex（不是 UUID）。

### 接口

```text
GET  /sessions?client=workbuddy|ide&accountId=<id>&uid=<客户端 uid>&variant=cn|ai&roots=<path>[;...]
     -> {sessions:[{id,title,updatedAt,messageCount,bytes,workspace}], source:{client,accountId,uid,variant,roots}}
POST /sessions/copy
     {client, fromAccountId, toAccountId, sessionIds:[...], options:{restart:boolean},
      fromAccount:{uid,variant}, toAccount:{uid,variant}, roots?:[...]}
     -> 202 {jobId}                     # 任务 type=session.copy
GET  /sessions/{client}/{id}?accountId=&uid=&variant=&roots=
     -> {id,title,updatedAt,messageCount,bytes,workspace,firstUserMessage,source}
POST /sessions/sync
     {client, link:{sourceAccountId,sourceSessionId,copies:[{accountId,sessionId,updatedAt,baselineHash?}]},
      targetAccountId, options:{overwrite:boolean},
      sourceAccount:{uid,variant}, targetAccount:{uid,variant}, roots?:[...]}
     -> 200 {status,appended,overwritten,conflict?,newUpdatedAt,newBaselineHash,...}
```

要点：

- **sidecar 没有账号库**：`accountId` 只做原样回显，真正的客户端侧身份靠 `uid`/`variant`
  （切号请求同理）。`workbuddy` 可省略 `uid`（从登录态文件的 `account.uid` 读，**不解密任何 token**）；
  `ide` 必须给 `uid`（解密 secret 属于切号侧的事，枚举路径不碰）。
- `roots` 覆盖数据根：1 条 = 源/目标同根（沙箱），2 条 = `[源, 目标]`（跨档沙箱）。
- 复制任务的结果：

```jsonc
{
  "ok": true, "client": "workbuddy", "fromAccountId": "acc_a", "toAccountId": "acc_b",
  "copiedCount": 1, "errorCount": 0,
  "copies": [{"sourceId":"...","newId":"...","status":"copied|already|error","error":{...},"workspace":"...","hadExistingTarget":false}],
  "linkSuggestion": {"client":"workbuddy","sourceAccountId":"acc_a",
                     "copies":[{"accountId":"acc_b","sessionId":"<newId>","updatedAt":"..."}]}
}
```

- **幂等**：新 id 由「客户端 + 源会话 + 目标账号」用 UUID v5 确定性派生，因此重放同一请求
  只会得到 `already`，不需要任何额外持久化（关联关系由主服务落库，sidecar 只回 `linkSuggestion`）。
- **源会话不动**：复制只读源行/源正文；目标正文用「临时文件 + rename」提交，失败先删新文件、
  再删新行、并按内存里的旧内容还原目标索引，不留半个会话。
- **不写 `~/.wb-switch`**：不做关联表 / 基线 / 操作日志 / 磁盘备份；还原点只在内存里。

### 关联同步语义（`POST /sessions/sync`）

「消息序列」按客户端取：WorkBuddy 是 JSONL 每条非空行；IDE / VS Code 是会话 `index.json`
的 `messages[]`（每条按消息文件内容取摘要）。逐条摘要用 **SHA-256**（跨进程/跨版本稳定），
会话自身 id 在摘要前换成 `<session>`/`<conv>` 占位符，因此「副本换了 id」不会被误判成内容不同。

| 关系 | `overwrite=false` | `overwrite=true` |
|---|---|---|
| 两边完全一致 | `noop` | `noop` |
| 目标是源的**严格前缀** | `appended`（只追加缺失尾部，零覆盖） | `appended` |
| 源是目标的严格前缀（目标已包含源） | `noop` + `targetAhead: true` | `noop`（不删目标内容） |
| 基线 == 源摘要（只有目标新增） | `noop` + `targetAhead: true` | `noop` |
| 基线 == 目标摘要（源被改写/回滚） | `conflict` | `overwritten` |
| 其余分歧（双方都改 / 重排 / 重写） | `conflict` + `{index,sourceCount,targetCount}` | `overwritten` |

- **baselineHash 缺失时保守**：只认「纯前缀」两条路径，其余一律 `conflict`；
  缺失会让 `baselineMissing=true`，但**不会**让写入变激进。
- `baselineHash` 只额外提供一道闸：能识别「目标自上次同步后被动过」（`baselineStale=true`），
  陈旧基线下仍按内容关系判定，前缀关系照旧安全追加。
- 返回：`{status, appended, overwritten, conflict?, newUpdatedAt, newBaselineHash,
  targetAhead, baselineStale, baselineMissing, sourceMessageCount, targetMessageCount,
  client, sourceAccountId, targetAccountId, sourceSessionId, targetSessionId}`；
  `newBaselineHash` = **同步后副本自身内容**的摘要（冲突未写入时即当前副本摘要），由主服务落库。
- 目标与源相同（同账号或同会话）→ `noop`（带 `reason`），不读不写。
- 写入：追加是「消息文件/正文行 + 索引条目」逐条补，最后一次性用临时文件 + rename 提交；
  覆盖是「先建 `.tmp-<id>` 目录/临时正文 → 旧目录改名为 `.bak-` → 提交 → 删备份」，
  失败按备份还原；源会话只读；与切号共用闸门（409 `session_sync_in_progress`）。
- 不持久化 link（主服务落库），不写 `~/.wb-switch`。

## 3. 构建与运行

```bash
# 构建（CARGO_HOME 按本机约定设为 E:/rust/cargo）
CARGO_HOME=E:/rust/cargo cargo build --release

# 直接运行（默认 127.0.0.1:7871）
./target/release/ofa-sidecar            # Windows: ofa-sidecar.exe
./target/release/ofa-sidecar --port 7872
OFA_SIDECAR_ADDR=127.0.0.1:7873 ./target/release/ofa-sidecar
```

便捷脚本（构建 + 启动，参数透传）：

```powershell
./run.ps1 -Port 7871          # PowerShell
```

```bash
./run.sh --port 7871          # Git Bash / POSIX
```

只允许绑定回环地址：`--addr 0.0.0.0:7871` 会被拒绝（sidecar 会写客户端登录态、关客户端进程，
不能对局域网暴露）。

## 4. 在主服务下启动

端口唯一来源是 `data/config.json` 的 `sidecar`（默认 7871，见架构 §2）。以下是主服务侧的
参考做法（Python，`server/ofa/`）：

```python
import os, subprocess, sys, time, httpx

SIDECAR_BIN = os.environ.get("OFA_SIDECAR_BIN", "sidecar/target/release/ofa-sidecar")
SIDECAR_ADDR = f"127.0.0.1:{cfg.sidecar_port}"          # cfg 读 data/config.json

proc = subprocess.Popen(
    [SIDECAR_BIN, "--port", str(cfg.sidecar_port)],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # 日志不允许带凭据，仍建议落文件
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
)

for _ in range(50):                                       # 最多等 ~5s
    try:
        if httpx.get(f"http://{SIDECAR_ADDR}/health", timeout=0.2).json().get("ok"):
            break
    except Exception:
        time.sleep(0.1)
else:
    # 拉起失败不算致命：切号类接口返回 sidecar_unavailable（见架构 §2）
    log.warning("sidecar 未就绪，切号功能暂不可用")
```

要点：

- **按需拉起 + 守护**：sidecar 崩溃不能拖垮主服务；主服务在切换类接口返回
  `sidecar_unavailable`。
- **不要暴露端口**：仅 loopback，不加 `OFA_ADMIN_TOKEN` 之外的外部鉴权。
- **退出顺序**：主服务退出前 `proc.terminate()`，避免残留进程占住 7871。

## 5. 安全边界

### 5.1 可选鉴权

- `OFA_SIDECAR_TOKEN` 非空时：除 `GET /health` 外**所有**端点（含 404 fallback）要求
  `X-OFA-Sidecar-Token`，比较实现是「两边先 SHA-256，再逐字节异或折叠」——长度差异不产生
  短路，失败统一 401 `unauthorized`，不回显期望值。
- 未设置时保持现状（本地开发）；启动日志会打一条 warning 提醒当前无鉴权。
- `/health` 有意豁免：它是主服务探活路径，且不返回任何业务数据。

### 5.2 输入校验与路径逃逸防护

- **会话 id**：`sessionId` / `link.sourceSessionId` / `link.copies[].sessionId` 一律要求
  `^[A-Za-z0-9_-]{1,128}$`（逐字符判定，无正则依赖）；`../`、`..\`、盘符绝对路径、
  NUL 字节、超长一律 400 `invalid_request`，在创建 job / 抢闸门之前就被挡下。
- **roots 策略**：请求里的 `roots` 先解析（canonicalize 已存在的最深祖先），必须位于
  `%USERPROFILE%`（或 `HOME`）下；越界 400 `invalid_request`。`OFA_SIDECAR_ALLOW_ROOTS`
  可显式放行额外前缀（测试/特殊部署），仍逐条解析后比较。
- **路径包含**：所有由客户端数据根拼出的路径（正文文件、会话目录、工作区索引、临时目录）
  在读写前都做「canonicalize 后 must start_with 数据根」校验；`../` 与指向外部的符号链接
  都会落到根外被拒绝（复制/同步/详情同一套）。
- **错误体脱敏**：`ApiError` 出口统一把绝对路径（盘符 / UNC / POSIX）替换成 `<path>`，
  `details` 里的字符串同样处理——错误响应不泄露路径全名。

### 5.3 其他

- token 只在 sidecar 内存里存在，**绝不落盘**：`POST /switch` 的凭据在任务结束时随
  `AccountPayload` 一起释放；任务对象只保留 `uidMasked` / 昵称 / 文件路径。
- **日志强制脱敏**：`logging::redact` 会把当前任务登记过的凭据替换成 `<redacted>`，
  日志行、任务 `message`、任务 `result` / `error`（含 `all` 的每端错误）全部经过它。
  回归用例：`tests/http_api.rs::logs_never_contain_tokens`。
- `AccountPayload` 手写 `Debug`，任何 `{:?}` 都只输出 `<redacted>`，且不实现 `Serialize`。
- **不写旧应用目录**：不读 `~/.wb-switch/accounts.json`，也不写 `~/.wb-switch/backups`。
- **写入前都有还原点，且只在内存**：
  - WorkBuddy：记住登录态文件原文，写失败按原文重写；
  - IDE / VS Code：记住既有 secret 明文，写后校验不过就重新注入旧值；
  - JetBrains：记住 `secret-storage.xml` 原文，失败按原文恢复（没有旧文件就删除新写的）；
  - `all`：每端各自回滚，不做跨端回滚。
- **不粗暴杀进程**：VS Code / IDE 走 core 的优雅退出（超时报错、不强杀）；
  JetBrains 用 `WM_SYSCOMMAND/SC_CLOSE`（AWT 只认这个）+ 对退出确认框补 Enter，
  只关「能映射到配置目录」的实例。
- CLI 不杀 node 进程（按映像名杀会误伤其它 node 程序），只回报 `restartRequired`。

## 6. 测试

```bash
CARGO_HOME=E:/rust/cargo cargo test
```

- `src/**` 单元测试：目标解析、账号体映射、uid 掩码、脱敏、任务序列化、闸门互斥、
  命令行参数、JetBrains XML 转义/序列化、版本探测、`all` 扇出顺序。
- `tests/logout.rs`：五端的登出与幂等（WorkBuddy 只删指定档位、IDE/VS Code 只删 secret 行且
  另一档 secret 与其它行保留、CLI 只删 `CODEBUDDY_AUTH_TOKEN` 且保留其它 env/顶层键、
  JetBrains 一次清所有装了插件的 IDE 且保留其它 Entry）、运行中 409（文件/行不变）、
  缺 variant / 未知 target / `all` / 非法 variant 400、坏 JSON 500 且文件不变、
  SQLite 空库无 `ItemTable` 视为未登录、响应不含 token/uid、HTTP 鉴权与 409/500 映射。
- `tests/clients_one.rs`：单端探测：五端分别返回对应 target 且与 `/clients` 条目逐字段一致、
  未知 target / `all` 400、无 token 401 且不触发探测、探测 panic 降级为 200 unavailable、
  `/clients` 聚合路由不受影响。
- `tests/accounts.rs`：`/clients` 的账号指纹：未启用鉴权时 `accounts` 为空且不读本地 uid、
  启用鉴权后正确返回 `variant`/`uidHash`、响应不含明文 uid、`accountId` 仍为 `null`、
  鉴权失败时**不触发探测**、`/health` 免鉴权且不含账号数据。
- `tests/http_api.rs`：`/health`、`/clients`、请求体解析、并发 409、结构化失败、
  日志无 token。全部注入假探测器 / 假执行器。
- `tests/switch_core.rs`：WorkBuddy / CLI 走真实 core 代码，用 **`WB_SWITCH_HOME`**
  把家目录指向临时目录（`~/.codebuddy`、`~/AppData/Local/CodeBuddyExtension/...` 都落进去）。
- `tests/sessions.rs`：会话第一片。WorkBuddy 用真实 `workbuddy.db`（含**旧 schema**、
  空会话、已删除会话、混入非 JSON 行）与 JSONL 正文；IDE 用真实目录树（含损坏工作区索引、
  损坏会话索引）。覆盖：枚举元数据、`custom_title` 优先、详情首条用户消息、新 id
  （UUID / 32hex）、归属改写（`user_id`）、正文 `sessionId` 替换、源会话逐字节不变、
  跨档双根复制、幂等 `already`、部分失败聚合、失败不留产物、HTTP 三条路由与并发 409
  （`session_copy_in_progress`）、结果无 token 字段。
- `tests/sync.rs`：VS Code 插件会话（枚举/详情/复制/幂等/与 IDE 的 id 隔离）+ 关联同步
  四态（`noop` / `appended` / `conflict` / `overwritten`）对 WorkBuddy 与 history 树各测一遍，
  外加 `targetAhead`、基线命中/陈旧、基线缺失的保守行为、覆盖时的 id 重映射、
  非法请求不占闸门、HTTP 层的 200 与 409（`session_sync_in_progress`）。
- `tests/security.rs`：鉴权（缺/错/等长错/空 token 401、正确 token 200、`/health` 豁免）、
  会话 id 非法集合（`../`、`..\`、盘符绝对路径、`/etc/passwd`、NUL、129 字符）、
  roots 越界 400 且错误体不回显路径、放行白名单、符号链接逃逸（无法建链接时跳过）、
  合法沙箱路径仍可用。
- `tests/switch_clients.rs`：ide / vscode / jetbrains / all 的沙箱测试：
  - 数据目录一律用 `Deps { data_dir / config_root }` 覆盖到临时目录；
  - 进程一律注入 `FakeControl`（真实关闭/启动一次都不会发生）；
  - Windows 上为临时目录生成 **真实 Local State 夹具**（DPAPI 保护随机密钥），
    因此「DPAPI + AES-256-GCM v10」写入路径真的跑通并被读回校验；
  - 覆盖：五端写入格式、跨版本 merge（旧会话私有键/旧账号条目保留）、
    运行中 + `restart=false` 拒绝且**不落盘**、`restart=true` 先关后写再开、
    关闭失败不写入、`all` 全成功 / 部分失败聚合 / 进度单调。

## 7. 缺口

1. **macOS / Linux**：`ide`、`vscode`、`jetbrains`、`all` 明确返回 `not_supported`
   （core 的 Safe Storage 在 macOS 走 Keychain + AES-128-CBC、Linux 走 Secret Service，
   本片未适配；`workbuddy` 仍是跨平台）。
2. **CLI 跨档位（cn ↔ ai）**：上游切档位还要重写
   `~/.codebuddy/local_storage/entry_<md5>.info` 运行时缓存；本片按「同档位」实现，
   跨档位显式返回 `not_supported`。
3. **CLI 进程关闭**：不结束运行中的 CLI 会话，只回报 `restartRequired`。
4. **Electron 三端版本探测**：依赖候选安装根里的 `package.json`；装在非标准目录时
   `version` 为 `null`（不影响切号）。
5. **`all` 的顺序依赖**：五端串行，最坏情况耗时叠加；不做跨端回滚、不做并发。
6. **会话边界**：
   - **主服务 link 表与 `/api/session-links*` 接口、前端页面**不在本片（下一片）；sidecar 只回
     `linkSuggestion` / `newBaselineHash`，不持久化。
   - IDE / VS Code 会话要求主服务显式提供 `uid`（本片不解密客户端登录 secret 取 uid）。
   - WorkBuddy 不写 `edge-sync-mapping`（与上游一致：交给客户端自己迁移）；不做会话内容级
     去重（只按「源会话 + 目标账号」判定是否已复制）。
   - 复制不做跨工作区的合并去重：目标工作区索引按「追加条目」合并，`current` 缺失/悬空时
     指向本次副本。
   - 同步只做「整段消息序列的前缀追加 / 整段覆盖」：不做逐条三方合并（真三方合并需要
     基线快照，主服务目前只存摘要）、不做冲突行级 diff、不做多副本扇出（一次一个目标）。
   - 同步不校验 `link.copies[].updatedAt`（只作展示字段），也不校验 link 的档位一致性。
7. **`accounts` 的判定是启发式**：`ide` 依赖「哪个档位更可能在用」，`vscode` 依赖插件缓存的
   非密域名；两者都只影响前端绿勾，判定不出就返回空（宁可不标，也不把指纹算到别的账号上）。
   `jetbrains` 没有便宜的本地 uid 来源，恒为空。
8. **`accounts` 只在启用 `OFA_SIDECAR_TOKEN` 后返回**：不带鉴权的 sidecar（默认本地开发）
   会返回空数组，即使本机确实登录着账号。
9. **`/logout` 不与切号 / 会话任务共用闸门**：它只清理登录态、不排队，调用方需保证没有
   进行中的切号/复制/同步任务，否则可能相互覆盖。
10. **`/logout` 的边界**：WorkBuddy 只删登录文件（不写官方 `.logged-out` 标记）；CLI 只删
   token（保留 region/baseUrl，跨档位切换仍需另行处理）；JetBrains 只删会话 key（插件安装与
   其它 secret 不动）；不解密、不校验、不删除 OFA 账号侧的凭据。

## 8. 目录

```
sidecar/
├── build.rs         # 从 wb-switch-core/Cargo.toml 读版本 → /health 的 coreVersion
├── src/
│   ├── main.rs      # 参数解析（只允许回环）、绑定、优雅退出
│   ├── lib.rs       # 模块装配
│   ├── api.rs       # axum 路由
│   ├── jobs.rs      # 任务存储 + 切换互斥 + 执行编排
│   ├── model.rs     # 请求体 / 目标 / 掩码
│   ├── error.rs     # 统一错误体
│   ├── logging.rs   # 强制脱敏日志
│   ├── probe.rs     # 五端探测（runningKnown / supported / version / accounts 指纹）
│   ├── security.rs  # 可选鉴权 / id 与 roots 校验 / 路径包含 / 错误体脱敏
│   ├── logout.rs    # 退出某一客户端的本机登录态（五端 + 幂等/运行中拒绝）
│   ├── sessions/    # 枚举 / 详情 / 复制 / 同步（workbuddy.rs + history.rs + sync.rs）
│   ├── win.rs       # Windows 进程与窗口最小系统调用面（非 Windows 空实现）
│   └── switch/
│       ├── mod.rs       # 分派 + 平台闸门 + 既有 secret 读取口径
│       ├── client.rs    # ClientControl：运行探测 / 优雅关闭 / 重开（可注入）
│       ├── workbuddy.rs # 桌面端登录态文件
│       ├── ide.rs       # CodeBuddy IDE（CN / 国际版）
│       ├── cli.rs       # CodeBuddy CLI settings env
│       ├── vscode.rs    # VS Code 插件 Safe Storage
│       ├── jetbrains.rs # JetBrains secret-storage.xml
│       └── all.rs       # 五端扇出与聚合
├── tests/
│   ├── support/     # 临时目录、FakeControl、DPAPI Local State 夹具
│   ├── http_api.rs
│   ├── switch_core.rs
│   ├── switch_clients.rs
│   ├── sessions.rs
│   ├── sync.rs
│   ├── logout.rs
│   ├── clients_one.rs
│   ├── accounts.rs
│   └── security.rs
├── run.ps1 / run.sh
└── README.md
```

## 9. 许可与归属

依赖并复用 `workbuddy-switch/crates/wb-switch-core`（MIT）的以下能力：

| 用途 | 复用方式 |
|---|---|
| WorkBuddy 登录态读写、进程关闭/启动、档位常量 | 直接调用 `auth_file` / `process` / `variant` |
| Chromium Safe Storage 加解密（DPAPI + AES-256-GCM / Keychain / Secret Service） | 直接调用 `vscode_cn_inject::inject_secret_for` / `read_secret_for` / `has_secret_row_for` |
| CodeBuddy IDE / VS Code 会话 JSON 格式 | 直接调用 `codebuddy_cn_ide::build_session_json`、`codebuddy_ide::build_session_json`、`vscode_ext::build_ext_session_json` |
| VS Code 关闭/重开（含窗口快照） | 直接调用 `vscode_ext::close_vscode_for_switch` / `relaunch_closed_editor` |
| CLI 会话存活判定 | `codebuddy_cli::has_live_session` |
| IDE / VS Code 会话枚举 | 直接调用 `vscode_session::list_sessions_in_store(<store>, ..)`（`CODEBUDDY_IDE_STORE` / `VSCODE_STORE`） |
| 同步判定口径 | 对照 `session_link::{decide_sync, is_ordered_prefix, is_strict_ordered_extension}` 的判定顺序；`vscode_session_sync::plan_sync_item` 的 fast-forward/overwrite 语义 |
| 会话路径约定 | `vscode_session::history_root_in`、`session::current_user_uid_at` |

因上游把相关实现设为私有、或其入口依赖账号库，以下部分**在本 crate 内按同一格式重写**
（MIT 归属同上，未复制账号库逻辑）：

- `jetbrains::secret-storage.xml` 的解析/序列化与目标发现（对照 `jetbrains.rs` 的
  `<application><component name="SecretStorage"><Scores>` 形态）；
- VS Code 目标描述符（secret key / 数据目录，对照 `vscode_ext.rs` 的私有 `VSCODE_TARGET`）；
- JetBrains 运行态探测与 `SC_CLOSE` 优雅关闭（对照 `jetbrains.rs` 的 `win_close` 思路）；
- CodeBuddy CLI 的 `settings.json` env 写入（对照 `codebuddy_cli.rs` 的常量与 `clean_bearer_token` 口径）；
- WorkBuddy 的进程控制沿用 core，仅补「内存还原点」这一步；
- WorkBuddy 会话的 SQL 列降级口径对照 `session::list_sessions_for_user_at`，
  正文替换口径对照 `write_copy_body`（`text.replace(cid, new_cid)`）；
- IDE / VS Code 会话复制的落盘格式（工作区索引合并、`conversation_entry`、引用改写）对照
  `vscode_session::{merge_workspace_index, conversation_entry, rewrite_conversation_id_references}`，
  本 crate 内重写以支持「副本一律取新 id」且把备份放在内存里；
- 同步的摘要/前缀/覆盖语义对照 `session_link`（逐条摘要 + 有序前缀）与
  `vscode_session_sync`（fast-forward / overwrite），但本 crate 用 SHA-256 便于把摘要
  作为 `baselineHash` 交给主服务持久化。

仓库根 `NOTICE.md` 的统一归属记录仍待 M4 补充；本目录只声明依赖关系与来源。
