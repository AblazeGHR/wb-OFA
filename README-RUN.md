# OFA 运行手册

面向「拿到仓库、构建一次、长期本机运行」的场景。开发期的前后端分离调试见 [README.md](README.md)。

- 服务只绑 `127.0.0.1`，单机单用户；不做局域网/公网暴露。
- 运行时只需要 `dist\` + Python 解释器；Rust 依赖（`wb-switch-core`）已 vendor 进仓库，
  构建与运行都**不再需要** `workbuddy-switch` 工作树。

## 1. 前置条件（一次性）

| 依赖 | 版本 | 本机约定路径 | 检查 |
|---|---|---|---|
| Python | 3.12+ | `E:\software\miniforge\python.exe` | `E:\software\miniforge\python.exe -V` |
| Node.js | 20+ | PATH | `node -v` |
| pnpm | 9+ | PATH | `pnpm -v` |
| Rust | 1.91+ | `CARGO_HOME=E:\rust\cargo` | `cargo -V` |

`build.ps1` 会按上表检查；缺哪个会直接报出来并中止。Python/`CARGO_HOME` 不在默认位置时：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -Python "C:\Python312\python.exe" -CargoHome "D:\cargo"
```

首次构建需要联网（pip 装依赖、pnpm 下前端包、cargo 下 crates.io 依赖）；之后都走本地缓存。

## 2. 构建

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

脚本做的事（可重复执行，dist 每次重建）：

1. 检查 `python` / `node` / `pnpm` / `cargo`；
2. `server\.venv` 不存在就创建，然后 `pip install -e "server[dev]"`（已存在则复用）；
3. `pnpm --dir web install` + `pnpm --dir web build`；
4. `cargo build --release --manifest-path sidecar\Cargo.toml`；
5. 组装 `dist\`：

```
dist\
├── server\                  ofa 包 + pyproject.toml（不含 .venv / tests / __pycache__）
├── web\dist\                前端静态文件（主服务在 / 上同源托管）
├── sidecar\ofa-sidecar.exe  本机切号 sidecar
├── scripts\
│   ├── start.ps1
│   ├── install-task.ps1
│   └── uninstall-task.ps1
└── README-RUN.md
```

构建结束会打印各阶段耗时与 dist 大小。`dist\` 已加入 `.gitignore`，不进版本库。

## 3. 启动

```powershell
powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Open
```

仓库里的 `scripts\start.ps1` 与 dist 里的那份等价，会自动找到 `dist\`（找不到就提示先构建）。

| 参数 | 默认 | 说明 |
|---|---|---|
| `-Port` | `7870` | 主服务端口 |
| `-ListenHost` | `127.0.0.1` | 只接受回环地址，填别的会拒绝启动 |
| `-DataDir` | `%USERPROFILE%\.ofa` | 数据目录，换一个即可多开互不干扰 |
| `-Python` | 自动探测 | 优先 `dist\server\.venv`、仓库 `server\.venv`、miniforge |
| `-Open` | 关 | 就绪后用默认浏览器打开首页 |
| `-Stop` | — | 停止监听该端口的进程（不启动服务） |

启动后：

- 首页 <http://127.0.0.1:7870/>
- 健康检查 <http://127.0.0.1:7870/api/health> → `{"ok":true,...}`

服务在前台运行，日志同时写文件（见 §6）。sidecar 由主服务按需拉起，不需要单独启动；
它只监听 `127.0.0.1:7871`，崩溃不会拖垮主服务（切号类接口会返回 `sidecar_unavailable`）。

## 4. 停止

```powershell
# 方式一：前台窗口按 Ctrl+C（推荐，优雅退出并回收 sidecar）
# 方式二：另一个窗口按端口停
powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Stop
# 换了端口就带上端口
powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Stop -Port 7872
```

`-Stop` 会打印要停的进程（名字/pid/路径）再结束它，作用于监听该端口的进程；随后再回收
sidecar（默认端口 `-Port + 1`，可用 `-SidecarPort` 覆盖），避免主服务被强制结束后
`ofa-sidecar.exe` 残留占用 7871。端口上若是别的程序，脚本会跳过并提示。

## 5. 登录自启（可选）

```powershell
# 先预演：只打印将要注册的任务，不做修改
powershell -ExecutionPolicy Bypass -File dist\scripts\install-task.ps1
# 确认后真注册（计划任务名 OFA-Local-Service）
powershell -ExecutionPolicy Bypass -File dist\scripts\install-task.ps1 -Confirm
```

- 触发条件：**当前用户登录时**，以普通权限、隐藏窗口运行 `start.ps1`，不弹 UAC；
- 无执行时长上限、关闭节电限制、同时只允许一个实例；
- 立即跑一次：`schtasks /Run /TN OFA-Local-Service`；看状态：`schtasks /Query /TN OFA-Local-Service`；
- 取消：`powershell -ExecutionPolicy Bypass -File dist\scripts\uninstall-task.ps1`
  （加 `-StopProcess` 顺带停掉正在跑的服务）。

计划任务方式没有控制台，排查看日志文件。

## 6. 数据目录与日志

默认 `%USERPROFILE%\.ofa`：

```
%USERPROFILE%\.ofa\
├── ofa.db        SQLite（WAL）账号库 + 设置 + 日志/统计
├── ofa.db-wal
└── logs\ofa-<时间戳>.log    每次 start.ps1 一个文件
```

- 账号凭据（access/refresh token、cookie、原始 auth JSON）用 Windows DPAPI 加密后落库，
  **绑定当前 Windows 用户**：换用户或换机器后解不开，需要重新扫码登录；
  备份/迁移时把 `ofa.db*` 一起拷，但不要指望跨用户可用。
- 同一时刻只允许一个实例用同一个数据目录（端口占用检查会拦住第二个）。
- 想跑第二份互不影响的实例：`start.ps1 -Port 7872 -DataDir D:\ofa-test -Open`。

## 7. 升级

```powershell
git pull
powershell -ExecutionPolicy Bypass -File scripts\build.ps1     # 重建 dist\
powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Stop
powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Open
```

- 数据目录不用动；启动时自动执行数据库迁移（`ofa/migrations/*.sql` 按版本号补跑）。
- 升级前建议先停服务再构建，避免 Windows 上 `ofa-sidecar.exe` 被占用导致复制失败。
- 前端有更新时不需要清浏览器缓存：静态文件名带 hash。

## 8. 卸载

```powershell
powershell -ExecutionPolicy Bypass -File dist\scripts\uninstall-task.ps1 -StopProcess
Remove-Item -Recurse -Force dist                                         # 程序文件
# 需要连账号数据一起删再执行（不可恢复，含加密凭据）：
# Remove-Item -Recurse -Force "$env:USERPROFILE\.ofa"
```

仓库本身（`server\`、`web\`、`sidecar\`、`server\.venv`、`node_modules`、`sidecar\target`）也可以直接删。

## 9. 端口与安全

| 端口 | 用途 | 绑定 |
|---|---|---|
| 7870 | Web GUI + `/api/*` + `/v1/*` 网关 | 只允许 `127.0.0.1` |
| 7871 | sidecar（内部，仅主服务调用） | 只允许 `127.0.0.1` |

- `start.ps1` 会拒绝非回环的 `-ListenHost`：本服务持有账号凭据并能关/重启本机客户端，
  暴露到局域网等于把账号交出去。**不要**做端口转发、反向代理或改绑 `0.0.0.0`。
- 默认只有本机可用；需要给同机其它进程加一道门时设 `OFA_ADMIN_TOKEN`，
  之后 `/api/*` 与 `/v1/*` 都要求 `Authorization: Bearer <token>`（管理端与网关密钥是两套凭据）。
- 未设 `OFA_ADMIN_TOKEN` 时，请求里出现 `X-Forwarded-For` / `X-Real-IP` / `Forwarded`
  会直接 401 `proxy_requires_admin_token`——这是为了防止本机反代把外部流量伪装成 loopback。
- sidecar 与主服务之间另有一套一次性 token：主服务自动拉起 sidecar 时生成
  `OFA_SIDECAR_TOKEN` 并只注入子进程环境（不落盘、不写日志），内部请求带
  `X-OFA-Sidecar-Token`。**若你要手动先启动 sidecar**，两边必须显式设置同一个
  `OFA_SIDECAR_TOKEN`，否则健康检查 401、主服务会把 sidecar 判为 down。
- 网关密钥只存 SHA-256 哈希，明文只在创建/轮换时显示一次。
- 请求体上限：`/api/*` 1 MiB（超出 413 `request_too_large`），`/v1/*` 32 MiB
  （可用 `OFA_MAX_API_BODY_BYTES` / `OFA_MAX_GATEWAY_BODY_BYTES` 覆盖）。
- 日志会脱敏（token、完整 uid 不进日志），但仍建议把 `%USERPROFILE%\.ofa` 当敏感目录对待。

## 10. 故障排查

| 现象 | 处理 |
|---|---|
| `端口 7870 已被占用` | `start.ps1 -Stop`，或换 `-Port 7871`… 注意别和 sidecar 端口撞 |
| `找不到 dist` / `dist 不完整` | 先跑 `scripts\build.ps1` |
| `找不到可用的 Python 解释器` | 先跑 `build.ps1`（建 `server\.venv`），或 `-Python` 指定 |
| `PATH 上没有 pnpm` | `npm install -g pnpm` |
| `PATH 上没有 cargo` | 装 Rust 1.91+，或用 `-CargoHome` 指到含 `bin\cargo.exe` 的目录 |
| 页面能开但 `/api/health` 里 `sidecar=down` | sidecar 未起来：确认 `dist\sidecar\ofa-sidecar.exe` 存在；端口 7871 是否被别的程序占用 |
| 手动起过 sidecar 后主服务报 sidecar down | 两边 `OFA_SIDECAR_TOKEN` 不一致：停掉旧 sidecar，让主服务自己拉起（推荐），或两边设同一个 token |
| `/api/*` 返回 401 `proxy_requires_admin_token` | 请求带了 `X-Forwarded-For` 等代理头但未设 `OFA_ADMIN_TOKEN`；直连或配置 token |
| 升级后启动报数据库错误 | 停服务后确认 `ofa.db` 未被占用；迁移文件在 `dist\server\ofa\migrations` |
