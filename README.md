# wb-OFA

WorkBuddy / CodeBuddy One-For-All：把本机账号切换、账号池、OpenAI/Anthropic 兼容网关、用量统计合并成一个本机服务。

- 单用户、仅本机（127.0.0.1），关键能力同时提供 REST 与 CLI，便于以后接远程。
- Web GUI 为唯一界面，不做桌面 App。
- 凭据独立存储并加密，不与 `~/.wb-switch`、workbuddy-manager、upstream/auths 混用。

设计文档：

- [架构](docs/ARCHITECTURE.md)
- [API 契约](docs/API_CONTRACT.md)
- [数据库 Schema](docs/DB_SCHEMA.md)

## 参考项目

OFA 的协议细节、交互取舍与部分实现思路参考了这些仓库（许可证与具体文件见
[NOTICE.md](NOTICE.md)）：

- **workbuddy-manager** — 腾讯扫码登录、积分解析、网关错误体与协议分流。
- **workbuddy-switch / wb-switch-core** — 五端切号、客户端探测、会话复制/关联；
  `wb-switch-core` 已整包 vendor 到 `sidecar/vendor`，运行与构建不再依赖同级工作树。
- **HanawaBanana/workbuddy2api** — 上游 chat 端点、请求头/会话头、token 刷新与账号池冷却。
- **codebuddy2api** — Responses / Anthropic 到 chat 的字段映射；刻意规避其响应缓冲等缺陷。
- **CangShui/workbuddy-gateway** — 仅参考 thinking 块回传的取舍方向，未复制代码。

此外仅使用公开依赖（FastAPI、Uvicorn、httpx、Pydantic、segno 等），见 `NOTICE.md`。

## 当前能力（P0 + P1）

- **账号**：国内/国际版扫码登录、独立账号库、DPAPI 加密凭据、实时积分与积分包到期、签到/活跃/保活、自动轮换（CLI）。
- **非目标**：旅行/抽奖/红包未实现（产品范围外），界面不提供相关入口。
- **切号**：WorkBuddy、CodeBuddy IDE、CodeBuddy CLI、VS Code 插件、JetBrains 插件五端；`all` 扇出与部分失败聚合。
- **会话**：三端会话枚举/详情/复制（新 id、源不变）、关联组持久化、增量同步（append/conflict/overwrite）。
- **网关**：`/v1/chat/completions`、`/v1/responses`、`/v1/messages`、`count_tokens`、`/v1/models`；账号池选号/冷却/粘性、401 刷新、真流式透传。
- **密钥与治理**：多密钥、配额、IP/CIDR 与模型白名单、版本限制、轮换/停用；请求日志、日/时用量、积分、P50/P95、模型目录、测试台。
- **本机统计**：CodeBuddy CLI、WorkBuddy 国内/国际、IDE/VS Code 插件会话的 Token 统计（只读、增量缓存、不存正文）。
- **界面**：Web GUI（含夜晚主题）、REST API、`ofa` CLI。

P2 明确不做：自动更新/签名发布、PostgreSQL 异地备份、红包/抽奖等运营彩蛋。

## 安全默认

- 仅绑定 `127.0.0.1`；反代头（`X-Forwarded-*`）在未设 `OFA_ADMIN_TOKEN` 时直接 401。
- sidecar 由主服务自动拉起并共享一次性 `OFA_SIDECAR_TOKEN`；会话 id 与 `roots` 有白名单与路径包含校验。
- 请求体上限 `/api` 1MB、`/v1` 32MB；HTML 带 CSP/nosniff/no-referrer。
- 管理 token 在浏览器只存 `sessionStorage`；网关密钥只存 SHA-256，明文仅创建/轮换时展示一次。

## 从旧应用导入账号（一次性）

新服务运行时**不读**旧账号库；需要迁移时用显式脚本：

```powershell
cd D:\project\wb-OFA
.\server\.venv\Scripts\python.exe scripts\import_legacy_accounts.py          # dry-run
.\server\.venv\Scripts\python.exe scripts\import_legacy_accounts.py --apply  # 写入
```

- 只读 `~/.wb-switch/accounts.json` 与 `workbuddy-manager/upstream/auths/*.json`。
- 按 `(variant, uid)` 去重，保留 access token 过期更晚的一条；可用 `--source wb-switch|manager` 限定来源。
- 凭据用 OFA 自己的 DPAPI 密钥重新加密落库，旧库不改。
- 数据目录：`ofa serve` 默认 `D:\project\wb-OFA\data`；`start.ps1` 默认 `%USERPROFILE%\.ofa`。两者不要混用，用 `-DataDir` 指定成同一个。

## 首次人工验收（无法自动化的部分）

1. `start.ps1 -Open` 后扫码登录 1 个账号（真实二维码）。
2. 在“本机”页对 CodeBuddy CLI 执行一次切号（会写 `~/.codebuddy/settings.json`，CLI 运行中会提示重启会话）。
3. 创建一把网关密钥，用任意 OpenAI 客户端请求 `/v1/models` 与 `/v1/chat/completions`。
4. 打开“Token 统计”点一次“重新扫描”，确认真实数据与图表。

## 构建与运行（自包含）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1      # 产出 dist\
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Open  # 启动
```

- 构建、启动/停止、数据目录、升级、卸载、端口与安全：见 [README-RUN.md](README-RUN.md)。
- 一键安装 Release（无需 Python/Node/Rust）：运行 `powershell -ExecutionPolicy Bypass -File scriptsuild-release.ps1`，产物为 `release\OFA-<版本>-win64.zip`；解压后双击 `install.cmd`，说明见 `packaging/README-RELEASE.md`。
- Rust 依赖 `wb-switch-core`（MIT）已 vendor 进 `sidecar/vendor`，构建与运行都不再需要
  同级的 `workbuddy-switch` 工作树；来源与同步方式见 [NOTICE.md](NOTICE.md)、
  `sidecar/vendor/wb-switch-core/VENDOR.md`。

## 全局 CLI

把 `ofa` 注册到 PATH（默认落到已在 PATH 的 `D:\node_npm\node_global`）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-cli.ps1
```

之后在任意目录可用：

```powershell
ofa serve                 # 启动服务（等价于 start.ps1 的核心步骤）
ofa status                # 查看服务与账号库
ofa accounts list --json
ofa switch cli <accountId>
ofa tokenstats overview --days 7
ofa --help
```

卸载注册：`scripts\install-cli.ps1 -Uninstall`。shim 会优先使用 `server\.venv` 与
`dist\sidecar\ofa-sidecar.exe`，仓库移动后重跑一次安装脚本即可。

## 前端开发（web/）

React 19 + Vite + TypeScript + Tailwind 4 + TanStack Query / Router，包管理 pnpm。

```bash
cd web
pnpm install
VITE_MOCK=1 pnpm dev   # 无后端，用内置契约样例跑通账号页与扫码登录
pnpm dev               # 有后端：/api、/v1 由 vite 代理到 127.0.0.1:7870
pnpm build             # 产物 web/dist，由主服务同源托管
pnpm test              # vitest + @testing-library/react
```

- `VITE_MOCK=1` 时 `src/lib/mock.ts` 接管全部 `/api` 请求（3 个样例账号与积分包、登录流程状态推进、积分刷新与签到任务、模型限额、调度设置、任务日志），不需要先启动 FastAPI。
- 已实现页面：账号、任务记录、本机（五端切号）、会话（浏览/复制）、关联会话、Token 统计、模型中心、测试台、密钥、请求日志、统计、设置（调度/外观/网关/自动轮换）。
- 主题支持 浅色 / 夜晚 / 跟随系统（顶栏图标与设置页都可切换）：`<html class="night">` 由 index.html 首帧内联脚本应用，避免闪白；偏好存 localStorage `ofa.theme`。
- 界面不展示任何 token；账号信息只有 `nickname` / `uidMasked`。

