# NOTICE

OFA 的部分协议细节与实现思路来自下列项目，均按其许可证使用：

## workbuddy-manager（MIT）

- 来源：`workbuddy-manager/server/services/tencent.py`、`realm.py`、`credits.py`
- 用途：腾讯扫码登录端点与请求头（`realm.py` 的端点差异、billing 路径回落顺序、
  设备指纹头派生）、积分解析口径（`package_remain` / `package_expiry`）、
  积分 60 秒缓存策略。
- 使用方式：按协议重写为 `ofa/tencent/*`，未逐字复制代码；注释中标明对应参考位置。

## workbuddy-switch / wb-switch-core（MIT）

- 来源：`crates/wb-switch-core/src/modules/oauth.rs`、`variant.rs`
- 用途：扫码登录状态机（start → poll → 落库）、`domain` 与版本一致性校验
  （防止把国际版 token 写进国内版账号）。
- 使用方式：按状态机语义重写为 `ofa/accounts/login.py`。

## 第三方依赖

- [segno](https://github.com/heuer/segno)（BSD-3-Clause）：二维码 PNG 生成（`ofa/accounts/login.py`）。
- FastAPI / Uvicorn / httpx / Pydantic（MIT / BSD）：HTTP 与数据模型。

`CangShui/workbuddy-gateway` 无 License，仅作只读思路参考，未复制其代码。
