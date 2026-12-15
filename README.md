# wb-OFA

**WorkBuddy / CodeBuddy One-For-All**：把扫码登录、五端切号、OpenAI / Anthropic 兼容网关、积分与 Token 统计合并到一个本机 Web 服务的 Windows 工具。

- 只监听 `127.0.0.1`，单机单用户，不对外网/局域网开放
- 凭据用 Windows DPAPI 加密，独立账号库，不和旧工具共用
- 提供 Web GUI、REST API、`ofa` CLI
- 提供免 Python 环境的一键安装 Release

> 当前版本：`0.1.0`（Windows 10/11 x64）

---

## 一键安装（Release）

1. 打开 [Releases](https://github.com/AblazeGHR/wb-OFA/releases)
2. 下载 `OFA-<版本>-win64.zip` 并解压
3. 双击 `install.cmd`

安装完成后会自动后台启动并打开 <http://127.0.0.1:7870/>。

| 项目 | 位置 |
|---|---|
| 程序 | `%LOCALAPPDATA%\Programs\OFA` |
| 数据 / 日志 | `%USERPROFILE%\.ofa` |
| 日志 | `%USERPROFILE%\.ofa\logs\ofa.log` |
| 快捷方式 | 开始菜单 `OFA`、`卸载 OFA`，桌面 `OFA` |

- 无需管理员权限、无需预装 Python / Node / Rust
- 开始菜单「卸载 OFA」卸载；默认保留账号数据，`uninstall.ps1 -RemoveData` 才会删除
- 升级：解压新版本 zip 再运行一次 `install.cmd`，数据保留
- 安装包未签名，首次运行 SmartScreen 可能提示“未知发布者”，选择“更多信息 → 仍要运行”

更详细的安装参数与说明见 [README-RELEASE](packaging/README-RELEASE.md)。

---

## 功能

### 账号

- 国内版 / 国际版扫码登录，账号库独立存储
- 积分总额、积分包数量、最近到期、全部积分包浏览（卡片/表格均可打开）
- 积分刷新、每日签到、活跃上报、保活
- **一键导出 / 导入凭据**（跨设备迁移）
  - 全部账号或单个账号导出为 JSON，包含 `accessToken / refreshToken`
  - 导入先 dry-run 预检，支持覆盖已存在账号
- **官方 Token 账号**：粘贴 `CODEBUDDY_AUTH_TOKEN`（JWT）直接保存为账号
  - 自动解析 uid / 昵称 / 过期时间 / 版本
  - 同 uid 已有扫码账号时保留原 `refreshToken`
  - 裸 token 没有 `refreshToken`，不能自动续期
- **自动续期**：每天 `22:00` 保活任务对到期 ≤ 3 天的账号刷新 token；网关 401 时按需刷新

### 五端切号

- WorkBuddy 桌面端
- CodeBuddy IDE
- CodeBuddy CLI
- VS Code 插件
- JetBrains 插件

直连切号走本机 sidecar，支持逐端探测与乐观 UI：目标端点击后立即显示为当前账号，失败自动回滚。

### 网关

兼容三种协议：

- `POST /v1/chat/completions`（OpenAI Chat）
- `POST /v1/responses`（OpenAI Responses）
- `POST /v1/messages` + `POST /v1/messages/count_tokens`（Anthropic Messages）

特性：

- `/v1/models` 模型目录
- 账号池选号、冷却、粘性
- 429 / 软限流台账：合并网关与 CodeBuddy CLI 日志，自动解析官方恢复时间
- 401 自动刷新 token 并原子写回
- 真流式透传
- 多密钥管理：配额、IP/CIDR 白名单、模型白名单、停用、轮换
- 请求日志、日/时用量、Token/积分统计、P50/P95

管理端点均在 `/api/*`；设置 `OFA_ADMIN_TOKEN` 后需要 `Authorization: Bearer <token>`。

### 统计与监控

- 请求日志与用量统计
- 模型中心 / 测试台
- Token 统计：只读扫描 CodeBuddy CLI、WorkBuddy 国内/国际版、CodeBuddy IDE、VS Code 插件会话
- 模型限额标识：卡片直接显示受限模型与恢复倒计时

### 设置

- 签到 / 保活 / 活跃任务时间
- 积分缓存与自动刷新间隔
- 自动轮换（CDK）
- 网关配置
- 主题：浅色 / 夜晚 / 跟随系统（首帧无闪白）
- **开机自启**：当前用户级 `HKCU\...\Run`，无需管理员

---

## 从源码运行

### 环境

- Windows 10/11 x64
- Python 3.12+
- Node.js 20+、pnpm 9+
- Rust 1.91+（仅构建 sidecar 需要；Release 不需要）

### 构建

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

产物在 `dist\`，包含后端、前端静态文件、sidecar 与启动脚本。

### 启动

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Open
```

默认地址 <http://127.0.0.1:7870/>，数据目录 `%USERPROFILE%\.ofa`（可用 `-DataDir` 指定）。

### 前端开发

```bash
cd web
pnpm install
VITE_MOCK=1 pnpm dev   # 无后端，使用内置契约 mock
pnpm dev               # 代理 /api、/v1 到 127.0.0.1:7870
pnpm build
pnpm test
```

### 构建 Release

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build-release.ps1
```

产物：`release\OFA-<版本>-win64.zip`。脚本会先用 PyInstaller 冻结 Python 后端与前端资源，再打包 sidecar 与安装脚本。

### CLI

```powershell
ofa serve
ofa status
ofa accounts list
ofa accounts export --out accounts.json --with-secrets --confirm
ofa accounts import --file accounts.json --apply
ofa switch cli <accountId>
ofa tokenstats overview --days 7
```

---

## 安全与数据

- 仅绑定 `127.0.0.1:7870`；sidecar 仅绑定 `127.0.0.1:7871`
- 账号凭据（access/refresh token、cookie 等）用 DPAPI 加密，绑定当前 Windows 用户
- 管理 token 在浏览器只存 `sessionStorage`；网关密钥只存 SHA-256，明文仅创建/轮换时展示一次
- 导出凭据是**明文**，仅用于本机/本人跨设备迁移，用完删除，不要上传网盘、聊天工具或 Git
- 本机客户端（sidecar、CLI）不读取 `HTTP_PROXY / ALL_PROXY`；上游请求可走系统代理
  - 如果 `ALL_PROXY` 使用 `socks5://`，Python 需要 `socksio`（项目已声明依赖）

### 端口

| 端口 | 用途 |
|---|---|
| 7870 | Web GUI、`/api/*`、`/v1/*` |
| 7871 | 内部 sidecar |

---

## 目录

```
server/        Python 后端（FastAPI、账号/网关/统计/迁移）
web/           React 19 + Vite + TypeScript + Tailwind 前端
sidecar/       Rust sidecar（vendor wb-switch-core）
packaging/     Release 安装/卸载脚本与冻结入口
scripts/       构建、启动、发布打包脚本
docs/          ARCHITECTURE / API_CONTRACT / DB_SCHEMA
NOTICE.md      参考项目与许可证说明
```

---

## 开发与测试

```powershell
# 后端
cd server
.\.venv\Scripts\python.exe -m pytest -q

# 前端
cd web
pnpm typecheck
pnpm test
pnpm build
```

- 后端：pytest（850+ 用例）
- 前端：Vitest + Testing Library（390+ 用例）
- 不要求真实上游账号的用例全部使用 mock / 临时目录

---

## 文档

- [架构](docs/ARCHITECTURE.md)
- [API 契约](docs/API_CONTRACT.md)
- [数据库 Schema](docs/DB_SCHEMA.md)
- [运行手册](README-RUN.md)
- [Release 安装说明](packaging/README-RELEASE.md)
- [参考项目与许可证](NOTICE.md)

---

## 参考项目

OFA 的协议细节、交互取舍与部分实现思路参考了以下仓库（许可证与具体文件见 [NOTICE.md](NOTICE.md)）：

- **workbuddy-manager** — 腾讯扫码登录、积分解析、网关错误体与协议分流
- **workbuddy-switch / wb-switch-core** — 五端切号、客户端探测、会话复制/关联；`wb-switch-core` 已整包 vendor 到 `sidecar/vendor`
- **HanawaBanana/workbuddy2api** — 上游 chat 端点、请求头/会话头、token 刷新与账号池冷却
- **codebuddy2api** — Responses / Anthropic 到 chat 的字段映射
- **CangShui/workbuddy-gateway** — 仅参考 thinking 块回传取舍，未复制代码

本项目运行不依赖上述仓库源码；sidecar 使用的 `wb-switch-core` 已随仓库 vendor（MIT）。

---

## 免责声明

本项目仅用于管理本人合法拥有的账号与本机客户端，请遵守上游服务条款。因导出凭据泄露、共享账号或违规使用造成的后果由使用者自行承担。
