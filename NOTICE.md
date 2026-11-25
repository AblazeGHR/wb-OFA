# NOTICE

OFA 的部分协议细节与实现思路来自下列项目，均按其许可证使用：

## workbuddy-manager（MIT）

- 来源：`workbuddy-manager/server/services/tencent.py`、`realm.py`、`credits.py`
- 用途：腾讯扫码登录端点与请求头（`realm.py` 的端点差异、billing 路径回落顺序、
  设备指纹头派生）、积分解析口径（`package_remain` / `package_expiry`）、
  积分 60 秒缓存策略。
- 使用方式：按协议重写为 `ofa/tencent/*`，未逐字复制代码；注释中标明对应参考位置。

## workbuddy-switch / wb-switch-core（MIT）

- 来源：`crates/wb-switch-core/src/modules/oauth.rs`、`variant.rs`、`checkin.rs`、`refresh.rs`
- 用途：扫码登录状态机（start → poll → 落库）、`domain` 与版本一致性校验、
  签到状态机语义（已签到=幂等、国际版跳过）、token 刷新头
  （`X-Refresh-Token` / `X-Auth-Refresh-Source: plugin`）与「剩余不足即续期」策略。
- 使用方式：按语义重写为 `ofa/accounts/login.py`、`ofa/tencent/checkin.py`、
  `ofa/tencent/refresh.py`。

## workbuddy-manager 内的 upstream（workbuddy2api 衍生，MIT）

- 来源：`upstream/internal/upstream/report.go`、`growth_reward.go`、`growth_bonus.go`、
  `internal/scheduler/scheduler.go`
- 用途：活跃上报端点（`POST /v2/report` 与 `chat_request_send` 事件字段）、
  成长任务端点（`/activity/growth/streak`、`/activity/growth/redeem`）、
  连登档位 7d/14d/28d 与「409/403 属正常态」的幂等口径。
- 使用方式：按协议重写为 `ofa/tencent/checkin.py` 的 `report_activity` /
  `growth_state` / `growth_redeem`。

## 第三方依赖

- [segno](https://github.com/heuer/segno)（BSD-3-Clause）：二维码 PNG 生成（`ofa/accounts/login.py`）。
- FastAPI / Uvicorn / httpx / Pydantic（MIT / BSD）：HTTP 与数据模型。

`CangShui/workbuddy-gateway` 无 License，仅作只读思路参考，未复制其代码。
