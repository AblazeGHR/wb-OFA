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
