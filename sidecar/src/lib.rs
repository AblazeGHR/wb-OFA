//! OFA sidecar：本机切号 / 客户端探测 HTTP 服务（`127.0.0.1:7871`）。
//!
//! 定位见 `docs/ARCHITECTURE.md` §2：主服务（FastAPI, 7870）把「写客户端登录文件 /
//! 关重启进程」这类平台相关动作交给本 sidecar；sidecar 无状态、不落盘账号、不读
//! `~/.wb-switch/accounts.json`。
//!
//! 分层：
//! - [`api`]：axum 路由与请求校验（契约见 `docs/API_CONTRACT.md` §6）
//! - [`jobs`]：任务存储、切换互斥（同一时刻只允许一个 switch job）
//! - [`switch`]：按 target 分派到 `workbuddy` / `cli`，其余返回 `not_supported`
//! - [`logout`]：退出某一客户端的本机登录态（只清凭据，不删账号）
//! - [`security`]：可选鉴权 / 输入校验 / 路径逃逸防护 / 错误体脱敏
//! - [`sessions`]：会话枚举 / 详情 / 复制 / 同步（WorkBuddy + IDE + VS Code）
//! - [`probe`]：五端客户端探测
//! - [`win`]：Windows 进程/窗口最小系统调用面（非 Windows 为空实现）
//! - [`logging`]：强制脱敏的日志层（token 永不入日志）
//! - [`model`]：请求 / 响应模型与掩码工具

pub mod api;
pub mod error;
pub mod jobs;
pub mod logging;
pub mod logout;
pub mod model;
pub mod probe;
pub mod security;
pub mod sessions;
pub mod switch;
pub mod win;

pub use api::{router, AppState};
pub use jobs::{Job, JobRuntime};
pub use model::{AccountPayload, SwitchInput, SwitchOptions, SwitchRequest, Target};
pub use probe::{AccountTag, ClientInfo, ClientsProbe, ClientsReport, DefaultProbe};
pub use sessions::{AccountRef, Client as SessionClient, CopyRequest, SessionDetail, SessionSummary};
pub use switch::{CoreRunner, RunError, SwitchRunner};

/// 路径依赖的 `wb-switch-core` 版本（构建期从上游 `Cargo.toml` 读取）。
pub const CORE_VERSION: &str = env!("WB_CORE_VERSION");

/// 默认监听地址：只绑回环，不对外暴露。
pub const DEFAULT_ADDR: &str = "127.0.0.1:7871";

/// 覆盖监听地址的环境变量（命令行 `--addr` 优先）。
pub const ADDR_ENV_VAR: &str = "OFA_SIDECAR_ADDR";
