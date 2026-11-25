# wb-OFA

WorkBuddy / CodeBuddy One-For-All：把本机账号切换、账号池、OpenAI/Anthropic 兼容网关、用量统计合并成一个本机服务。

- 单用户、仅本机（127.0.0.1），关键能力同时提供 REST 与 CLI，便于以后接远程。
- Web GUI 为唯一界面，不做桌面 App。
- 凭据独立存储并加密，不与 `~/.wb-switch`、workbuddy-manager、upstream/auths 混用。

设计文档：

- [架构](docs/ARCHITECTURE.md)
- [API 契约](docs/API_CONTRACT.md)
- [数据库 Schema](docs/DB_SCHEMA.md)

开发状态：M1（账号登录与账号库）进行中。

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

- `VITE_MOCK=1` 时 `src/lib/mock.ts` 接管全部 `/api` 请求（3 个样例账号、登录流程状态推进、积分刷新与签到任务、调度设置、任务日志），不需要先启动 FastAPI。
- 已实现页面：账号、任务记录、本机（五端切号）、会话（浏览/复制）、设置（调度/外观/网关）、密钥、请求日志、统计；模型中心与测试台在下一片。
- 主题支持 浅色 / 夜晚 / 跟随系统（顶栏图标与设置页都可切换）：`<html class="night">` 由 index.html 首帧内联脚本应用，避免闪白；偏好存 localStorage `ofa.theme`。
- 界面不展示任何 token；账号信息只有 `nickname` / `uidMasked`。

