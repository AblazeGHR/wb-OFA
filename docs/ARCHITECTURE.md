# 架构（OFA）

## 1. 目标与非目标

**目标**：单机单用户，把本机所有 CodeBuddy / WorkBuddy 相关能力合并为一个可维护的服务：

- 账号库与扫码登录（国内版 / 国际版）
- 五端账号切换：WorkBuddy 桌面端、CodeBuddy IDE、CodeBuddy CLI、VS Code 插件、JetBrains 插件
- 会话复制与跨账号关联
- 账号池运营：签到、保活、积分/额度、模型目录
- OpenAI Chat / OpenAI Responses / Anthropic Messages 兼容网关
- 密钥分发、IP/模型白名单、配额与限流
- 请求日志、用量/Token/积分统计、仪表盘
- REST + CLI 双入口，为未来远程访问预留鉴权

**非目标**：多租户、公网运营、桌面 App、自动更新签名、PostgreSQL 异地备份、红包/抽奖。

## 2. 运行时拓扑

```
浏览器  ──HTTP──>  127.0.0.1:7870  (FastAPI: Web 静态 + /api/* + /v1/*)
                        │
                        ├── SQLite (WAL)  data/ofa.db
                        └── Rust sidecar  127.0.0.1:7871  (仅本机，内部)
                                 │
                                 └── 写入各客户端登录文件 / 进程关闭重开

外部上游：腾讯 copilot / billing 接口（httpx，异步）
```

- 主服务单进程，但**网关转发与管理 API 共享事件循环**时必须保证管理 API 不被阻塞：所有上游调用超时受控，禁止在请求路径同步写大日志。
- sidecar 由主服务按需拉起与守护；sidecar 崩溃不拖垮主服务，主服务在切换类接口返回明确错误。
- 端口的唯一来源是 `data/config.json`（可用环境变量覆盖）：`web=7870`、`sidecar=7871`。

## 3. 目录布局

```
wb-OFA/
├── server/
│   ├── pyproject.toml
│   └── ofa/
│       ├── main.py            # app factory、静态托管、路由注册
│       ├── config.py          # 配置与路径
│       ├── db.py              # SQLite 连接、迁移、事务
│       ├── models.py          # Pydantic 模型（与 API_CONTRACT 对齐）
│       ├── jobs.py            # 进程内任务队列（进度、取消、结果）
│       ├── security/          # DPAPI 加密、token 脱敏
│       ├── accounts/          # 账号库、登录流程、积分、签到
│       ├── gateway/           # /v1 协议适配、账号池、密钥、限流
│       ├── api/               # /api 路由
│       └── cli.py             # ofa 命令
├── web/                       # React 19 + Vite + TS
├── sidecar/                   # Rust: ofa-sidecar（wb-switch-core 适配层）
├── docs/
└── data/                      # 运行时数据，gitignored
```

Python 包名 `ofa`，CLI 命令 `ofa`。前端构建产物 `web/dist`，由主服务托管。

## 4. 账号与凭据

- 账号库是**唯一真源**：`data/ofa.db` 的 `accounts` + `account_secrets`。
- 密钥字段（access/refresh token、cookie、原始 auth JSON）加密后落库：Windows 用 DPAPI（`CryptProtectData`），密钥绑定当前用户；非 Windows 先做明确的“不支持”错误，不静默降级明文。
- API/日志/错误信息中永远只出现 `uidMasked`、昵称；禁止打印 token、完整 uid、手机号。
- 与旧应用隔离：不读取也不写入 `~/.wb-switch/accounts.json`、`workbuddy-manager` 的 `data/`、`upstream/auths/`。切号时只写客户端自身的登录文件，这是唯一共用点。
- 同一时刻只允许一个切换任务；切换前检测旧 `wb-switch` 是否在运行并提示，不自动杀它。

## 5. 性能预算（硬约束）

7864 的教训：页面等上游超时、30 秒扇出轮询、首屏等 JS。新服务必须满足：

| 场景 | 预算 |
|---|---|
| 首屏可交互 | < 1.5s（本机、冷缓存） |
| 页内交互反馈 | < 200ms |
| 账号列表返回 | < 100ms（只读缓存快照） |
| 积分/账号刷新 | 立即返回 `202 + jobId`，进度由轮询/SSE 推送 |
| 上游连接 / 读取超时 | 3s / 10s，禁止 60s 长等 |
| 单次切号 | < 10s（不含客户端重启） |
| 网关首字（不含模型生成） | P95 < 5s |

实现要求：

- 所有外部调用有超时与重试上限；失败快速返回结构化错误，UI 显示“数据过期 N 秒”而不是转圈。
- 前端路由级 code split；不打包 CJK 字体（用系统字体栈）；列表 > 100 行使用虚拟化。
- 后台任务（积分刷新、签到、保活）串行化到各自队列，不阻塞 HTTP。

## 6. 安全边界

- 默认只绑 `127.0.0.1`。设置 `OFA_ADMIN_TOKEN` 后，`/api/*` 与 `/v1/*` 要求 Bearer；未设置时仅接受本机直接访问。
- **反代防线**：未设 `OFA_ADMIN_TOKEN` 时，请求若带 `X-Forwarded-For` / `X-Real-IP` / `Forwarded` 一律 401（`proxy_requires_admin_token`），防止 nginx/端口转发把远程请求伪装成本机。
- **sidecar 鉴权**：主服务自动拉起 sidecar 时生成一次性 `OFA_SIDECAR_TOKEN` 写入子进程 env，所有内部请求带 `X-OFA-Sidecar-Token`；外部 sidecar 需共享同一 token。`/health` 不校验。
- **请求体上限**：`/api/*` 1MB、`/v1/*` 32MB（环境变量可调）；超限 413，chunked 同样生效。
- **响应头**：HTML 加 CSP（`default-src 'self'`，允许同源内联样式/脚本）、`nosniff`、`Referrer-Policy: no-referrer`。
- 管理端与网关密钥分离：网关 key 只能调 `/v1/*`，不能调 `/api/*`。
- 密钥只存 SHA-256 哈希；明文只在创建时返回一次。
- 审计：登录、切号、删除账号、密钥变更写 `audit_logs`。
- 数据保留：`jobs` 保留 30 天且最多 5000 条；`api_key_ips` 每 key 最多 5000 行；启动与每日 03:00 清理。

## 7. 技术选型

- Python 3.12（`E:/software/miniforge/python.exe -m venv .venv`），FastAPI + uvicorn + httpx + Pydantic v2，SQLite（WAL）。
- 前端 React 19 + Vite + TypeScript + TanStack Query + Tailwind 4；不用 Next.js/SSR。
- sidecar Rust 1.91，复用 `workbuddy-switch/crates/wb-switch-core`（MIT）；开发期用 path 依赖，交付前 vendor 进仓库并保留 LICENSE。
- 测试：pytest + pytest-asyncio；前端 vitest；sidecar cargo test。

## 8. 里程碑

- **M1**：账号库、扫码登录（CN/AI）、积分查询、账号 REST + CLI、Web 壳与账号页。验收：登录 1 个号，列表 1s 内出数据，CLI 与 Web 一致。
- **M2**：五端切号（sidecar）、会话复制/关联、签到/保活/自动轮换。
- **M3**：网关三协议、账号池、密钥/配额/白名单、日志与统计、模型中心、测试台。
- **M4**：整合验收、性能压测、部署脚本（Windows 服务/开机启动）、文档。

## 9. 许可与归属

- 复用 `workbuddy-switch`（MIT）、`workbuddy-manager`（MIT）、`HanawaBanana/workbuddy2api`（MIT）的代码或协议细节时，在 `NOTICE.md` 记录来源与许可证。
- `CangShui/workbuddy-gateway` 无 License，只读参考思路，不复制代码。
