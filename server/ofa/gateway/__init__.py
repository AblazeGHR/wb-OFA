"""M3 网关内核：上游直连、账号池、密钥校验、OpenAI Chat 兼容端点。

模块边界：

- `upstream`：腾讯 `/v2/chat/completions` 与 token 刷新、模型目录；只碰 HTTP 与错误分类。
- `pool`：选号、冷却、会话粘性、单账号并发上限；只碰内存状态与账号快照。
- `auth`：`api_keys` 表校验（sha256）、变体/模型/IP/配额；CRUD 不在本片。
- `chat` / `models`：`/v1` 端点；`router` 汇总后由 `main` 挂到 `/v1`。
- `errors`：OpenAI 原生错误体（本包内所有错误都走它，不用 `/api` 的契约错误体）。

约束（docs/ARCHITECTURE.md §4/§5）：日志与错误里不出现 token、完整 uid、手机号；
流式响应逐块透传，绝不整包缓冲，也不把完整响应体落盘。
"""
