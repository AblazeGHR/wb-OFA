# ofa-sidecar（Rust）

OFA 的**本机切号 sidecar**：一个只绑 `127.0.0.1:7871` 的内部 HTTP 服务，负责
「写客户端登录态 / 关重启客户端进程 / 探测客户端安装与运行状态」这类平台相关动作。
主服务（FastAPI，`127.0.0.1:7870`）独占 SQLite 与账号库，sidecar **无状态**：不落盘账号、
不读 `~/.wb-switch/accounts.json`，重启后任务列表清空。

- 架构定位：[docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) §2、§4、§6
- 内部契约：[docs/API_CONTRACT.md](../docs/API_CONTRACT.md) §6、§7
- 复用的上游核心：`workbuddy-switch/crates/wb-switch-core`（MIT），path 依赖

## 1. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | `{"ok":true,"coreVersion":"0.1.57"}` |
| GET | `/clients` | 五端探测：`{"clients":[...],"probedAt":"..."}` |
| POST | `/switch` | `202 {"jobId":"job_..."}`；冲突 `409 switch_in_progress` |
| GET | `/jobs/{id}` | 任务进度/结果；不存在 `404 job_not_found` |

错误统一为 `{"error":{"code","message","details"}}`（错误码见契约 §7）。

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

## 2. 支持的 target（本里程碑）

| target | 状态 | 实现要点 |
|---|---|---|
| `workbuddy` | ✅ 已实现 | `wb-switch-core::auth_file` 写登录态 + `process` 关/重启客户端 |
| `cli` | ✅ 已实现（仅 Windows） | 写 `~/.codebuddy/settings.json` 的 `env.CODEBUDDY_AUTH_TOKEN` |
| `ide` / `vscode` / `jetbrains` / `all` | ❌ `not_supported` | 见 §7 缺口 |

`POST /switch` 对未实现的 target **直接返回 400 `not_supported`**（不创建任务）；
`GET /clients` 里对应条目 `supported=false`。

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
# PowerShell
./run.ps1 -Port 7871
```

```bash
# Git Bash / POSIX
./run.sh --port 7871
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

- token 只在 sidecar 内存里存在，**绝不落盘**：`POST /switch` 的凭据在任务结束时随
  `AccountPayload` 一起释放；任务对象只保留 `uidMasked` / 昵称 / 文件路径。
- **日志强制脱敏**：`logging::redact` 会把当前任务登记过的凭据替换成 `<redacted>`，
  日志行、任务 `message`、任务 `result` / `error` 全部经过它（见 `src/logging.rs`）。
  回归用例：`tests/http_api.rs::logs_never_contain_tokens`。
- `AccountPayload` 手写 `Debug`，任何 `{:?}` 都只输出 `<redacted>`，且不实现 `Serialize`。
- 不写 `~/.wb-switch/`（旧应用目录）：不做 core 的「备份到 `~/.wb-switch/backups`」一步，
  旧凭据由主服务在 `data/ofa.db` 里保留。
- 不做「杀 node 进程」这类粗放操作：CLI 路径只写配置并提示需要重启会话。

## 6. 测试

```bash
CARGO_HOME=E:/rust/cargo cargo test
```

- `src/**`：单元测试（目标解析、账号体映射、uid 掩码、脱敏、任务序列化、闸门互斥、
  命令行参数、路径守卫）。
- `tests/http_api.rs`：`/health`、`/clients`、请求体解析、并发 409、结构化失败、
  日志无 token。全部注入假探测器 / 假执行器，不碰真实客户端。
- `tests/switch_core.rs`：真实 core 路径。用 **`WB_SWITCH_HOME`** 把家目录指向临时目录
  （`~/.codebuddy`、`~/AppData/Local/CodeBuddyExtension/...` 都会落进去），
  断言登录态文件格式、`allAccounts` 合并、退出标记清理、跨档位拒绝等，
  **写不到真实客户端**；所有用例 `restart=false`，不关不启任何进程。

## 7. 缺口（下一里程碑）

1. **`ide`（CodeBuddy IDE）**：core 已有 `codebuddy_ide::{build_session_json, switch_account}`，
   但它们从 `~/.wb-switch/accounts.json` 取账号，需要先把账号体从「账号库驱动」改成
   「入参驱动」（类似本 crate 对 `auth_file` 的用法）。
2. **`vscode`**：写 `state.vscdb` 的 Safe Storage secret，core 的写入口同样耦合账号库。
3. **`jetbrains`**：同上，且 core 未暴露「是否在运行」的公开探测。
4. **`all`**：需要主服务或 sidecar 做多目标扇出 + 失败聚合语义（目前直接 `not_supported`）。
5. **CLI 跨档位（cn ↔ ai）**：上游切档位还要重写
   `~/.codebuddy/local_storage/entry_<md5>.info` 运行时缓存；本片按「同档位」实现，
   跨档位显式返回 `not_supported`，避免写出「token 变了但站点没变」的半成品。
6. **CLI 进程关闭**：不强制结束运行中的 CLI 会话（Windows 上跑在 node 里，按映像名杀会
   误伤其它 node 程序），只回报 `restartRequired` 让主服务提示用户重启会话。
7. **会话复制 / 关联**：明确不在本片范围。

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
│   ├── probe.rs     # 五端探测
│   └── switch/      # workbuddy.rs / cli.rs，其余 target 返回 not_supported
├── tests/           # HTTP 契约测试 + core 路径沙箱测试
├── run.ps1 / run.sh
└── README.md
```

## 9. 许可与归属

依赖 `wb-switch-core`（workbuddy-switch 项目，MIT）。仓库根 `NOTICE.md` 的统一归属记录
仍待 M4 补充；本目录只声明依赖关系与来源，不复制上游代码。
