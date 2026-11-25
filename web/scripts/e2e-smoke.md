# 前端 × 真实后端 e2e 冒烟

本文件记录 2026-11-26 在 `D:/project/wb-OFA-wt-web` 做的真实联调步骤，可照着重跑。
全程**不使用 mock**（不要设 `VITE_MOCK`），数据目录用 `.data-e2e`（已在 `.gitignore`）。

## 0. 准备

```bash
cd D:/project/wb-OFA-wt-web
git merge main                       # 带上 server/ 与 sidecar/

cd server
E:/software/miniforge/python.exe -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[dev]"

cd ../web
pnpm install
pnpm build                           # 产物 web/dist，供后端静态托管
```

## 1. 启动后端

```bash
cd D:/project/wb-OFA-wt-web/server
OFA_DATA_DIR=D:/project/wb-OFA-wt-web/.data-e2e \
OFA_LOGIN_FLOW_TTL=12 \
./.venv/Scripts/ofa.exe serve          # 127.0.0.1:7870
```

- `OFA_LOGIN_FLOW_TTL=12` 只为把「二维码过期」压缩到 12 秒，生产默认 300 秒。
- 带管理端鉴权的实例（401 场景）另起一个，互不干扰：

```bash
OFA_DATA_DIR=D:/project/wb-OFA-wt-web/.data-e2e-token \
OFA_ADMIN_TOKEN=e2e-admin-token \
./.venv/Scripts/ofa.exe serve --port 7873
```

两种前端托管方式都验：

| 方式 | 地址 | 状态 |
|---|---|---|
| 后端静态托管（`web/dist`） | http://127.0.0.1:7870/ | ✅ 根路径可用；`/accounts` 等深链 404（后端无 SPA fallback，见「已知缺口」） |
| Vite dev 代理 | `pnpm dev --port 5176` → http://127.0.0.1:5176/accounts | ✅ `/api`、`/v1` 代理到 7870 |

## 2. 接口冒烟（curl）

```bash
BASE=http://127.0.0.1:7870
curl -s $BASE/api/health
curl -s $BASE/api/accounts
curl -s $BASE/api/settings
curl -s -X PUT -H 'Content-Type: application/json' \
     -d '{"credits":{"cacheTtlSec":120}}' $BASE/api/settings
# 非法值应 422：scheduler.active.times 必须是非空数组
curl -s -X PUT -H 'Content-Type: application/json' \
     -d '{"scheduler":{"active":{"times":[]}}}' $BASE/api/settings

# 扫码登录：201（新建）/ 200（同 variant 复用）→ pending → expired
curl -s -X POST -H 'Content-Type: application/json' \
     -d '{"variant":"cn"}' $BASE/api/auth/login/start
curl -s $BASE/api/auth/login/<flowId>
# 12 秒后再取 → {"status":"expired"}
curl -s -X POST $BASE/api/auth/login/<flowId>/cancel

# 签到：202 + jobId；空库时 job.total=0 且立即 done
curl -s -X POST $BASE/api/accounts/checkin
curl -s $BASE/api/jobs/<jobId>
curl -s "$BASE/api/checkin/logs?limit=10&accountId=<id>"
```

已验证的关键事实：

- `GET /api/settings` 是顶层 `{scheduler, credits}`；`times` 为 `"HH:MM"`，服务端去重升序、**每组非空且最多 6 个**；`cacheTtlSec` 范围 **0-3600**，`staleSec` **60-86400**。
- `PUT` 支持嵌套部分补丁，返回完整配置并立即热生效（调度器日志可见 `调度配置已热更新`）。
- `POST /api/auth/login/start` 返回 **201**（新建）或 200（复用），`qrImageDataUrl` 是真实 PNG data URL，`pollIntervalMs=1500`。
- `POST /api/accounts/checkin` 空库返回 `total=0` 且立即 `done`；有账号但无凭据时逐账号 `failed/skipped` 并写 `checkin_logs`。
- 设置 `OFA_ADMIN_TOKEN` 后 `/api/*` 全部 401（含 `/api/health`），错误体 `{"error":{"code":"unauthorized","message":"管理员 token 无效或缺失","details":{}}}`。

## 3. 注入积分三态样例（可选）

```bash
D:/project/wb-OFA-wt-web/server/.venv/Scripts/python.exe web/scripts/seed-e2e-accounts.py --reset
```

生成 `acc_e2e_null / acc_e2e_stale / acc_e2e_error` 三个账号，分别对应 `credits=null`、`stale=true`、带 `error` 的旧值。
只写 `accounts` 表、不写凭据，所以对它们签到会走失败路径 —— 正好覆盖 job 报错与任务记录。

## 4. 浏览器验收清单

夜晚主题首帧（设置 `localStorage.ofa.theme=night` 后刷新）：

```js
// 期望：html class 含 night、color-scheme=dark、body 背景 rgb(15, 17, 21)
({ cls: document.documentElement.className, scheme: document.documentElement.style.colorScheme,
   bg: getComputedStyle(document.body).backgroundColor })
```

逐项：

1. `/api/health` 与静态首页：顶栏显示「服务正常 · sidecar 未运行」+ 版本/运行时长。
2. 账号页三种积分状态：`未查询` / `已过期 · N 分钟前` / `更新失败 · N 分钟前`（错误明细在 title）。
3. 扫码登录：添加账号 → 国内版 → 真实二维码 → `等待扫码` → 12 秒后 `二维码已过期，请重新获取` → 重新获取得到**新 flowId** → `取消登录` 触发 `POST /cancel` 200 且弹窗关闭。
4. 设置：改动一次时刻/开关 → 保存 → 后端 `GET` 立即可见 → 刷新页面仍是新值；`422` 用故障注入验证（见下）。
5. 签到：账号页「全部签到」→ 进度条 202+job → 任务记录页出现 `checkin` 记录（失败会带原因）。
6. 401：打开 7873 实例 → 顶栏「需要管理端 token」+ 页面内输入框；错 token 保持提示；正确 token 后自动回源、显示空态，token 只进 `localStorage.ofa.adminToken`，不出现在 DOM。

422 故障注入（前端校验与后端一致，正常操作构造不出非法值）：

```js
await page.route('**/api/settings', async (route) => {
  if (route.request().method() === 'PUT') {
    const body = route.request().postDataJSON() || {};
    body.scheduler = { ...(body.scheduler || {}), active: { enabled: true, times: [] } };
    await route.continue({ postData: JSON.stringify(body) });
    return;
  }
  await route.continue();
});
```

期望：保存失败横幅显示后端原文 `scheduler.active.times 必须是非空数组`，保存按钮恢复可点，后端数据未被修改。

## 5. 清理

```bash
# 按端口找 PID 后结束（Windows）
netstat -ano | grep "LISTENING" | grep ":7870 "
taskkill //PID <pid> //F

rm -rf .data-e2e .data-e2e-token      # 都是 gitignored 的临时目录
```

## 已知缺口（后端，未改代码，等派单）

- **静态托管无 SPA fallback**：`StaticFiles(html=True)` 只服务真实文件，`/accounts`、`/tasks`、`/settings` 直接访问 404。当前只能从 `/` 进入再用前端路由跳转；刷新深链会 404。
  建议后端加一条 `GET /{path:path}` 兜底返回 `dist/index.html`（`/api/*`、`/v1/*` 之外）。
- **`POST /api/accounts/checkin` 空库也建 job**：返回 `total=0` 立即 done。前端已按「没有需要处理的账号」显示，但若希望直接 4xx 需后端调整。
- **M2 端点缺失**：日志里可见外部客户端请求 `/api/clients`、`/api/sessions` 均 404（该后端构建不含切换/会话 API），与本片前端无关。
