//! 切号执行层：按 target 分派到具体实现。
//!
//! 本里程碑只实现 Windows 上的两条路径：
//! - `workbuddy`：`wb-switch-core::auth_file` + `process`（关进程 → 写登录态 → 重启）；
//! - `cli`：CodeBuddy CLI 的 `settings.json` env 认证（见 [`cli`] 里的复用手法说明）。
//!
//! 其余 target 一律 [`RunError::not_supported`]，由上层转成 `not_supported` 响应。

pub mod cli;
pub mod workbuddy;

use serde_json::Value;

use crate::error::code;
use crate::model::{SwitchInput, Target};

/// 执行失败。
#[derive(Debug, Clone)]
pub struct RunError {
    pub code: &'static str,
    pub message: String,
    pub details: Value,
}

impl RunError {
    pub fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            details: serde_json::json!({}),
        }
    }

    pub fn with_details(mut self, details: Value) -> Self {
        self.details = details;
        self
    }

    pub fn not_supported(message: impl Into<String>) -> Self {
        Self::new(code::NOT_SUPPORTED, message)
    }

    pub fn invalid_request(message: impl Into<String>) -> Self {
        Self::new(code::INVALID_REQUEST, message)
    }

    pub fn client_state_error(message: impl Into<String>) -> Self {
        Self::new(code::CLIENT_STATE_ERROR, message)
    }

    pub fn client_not_installed(message: impl Into<String>) -> Self {
        Self::new(code::CLIENT_NOT_INSTALLED, message)
    }

    pub fn process_error(message: impl Into<String>) -> Self {
        Self::new(code::PROCESS_ERROR, message)
    }

    pub fn io_error(message: impl Into<String>) -> Self {
        Self::new(code::IO_ERROR, message)
    }

    pub fn internal(message: impl Into<String>) -> Self {
        Self::new(code::INTERNAL_ERROR, message)
    }
}

impl std::fmt::Display for RunError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for RunError {}

/// 可注入的切号执行器（生产用 [`CoreRunner`]；测试注入假实现以控制时序与结果）。
pub trait SwitchRunner: Send + Sync {
    fn name(&self) -> &'static str;
    /// `progress(percent, message)` 由编排层注入，负责回写任务进度。
    fn run(&self, input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError>;
}

/// 基于 `wb-switch-core` 的真实执行器。
#[derive(Debug, Default, Clone, Copy)]
pub struct CoreRunner;

impl CoreRunner {
    pub fn new() -> Self {
        Self
    }
}

impl SwitchRunner for CoreRunner {
    fn name(&self) -> &'static str {
        "core"
    }

    fn run(&self, input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        dispatch(input, progress)
    }
}

/// 按 target 分派（测试可直接调用，不必经过 Job 编排）。
pub fn dispatch(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    match input.target {
        Target::Workbuddy => workbuddy::run(input, progress),
        Target::Cli => cli::run(input, progress),
        other => Err(RunError::not_supported(format!(
            "target={} 的切号尚未实现（本里程碑仅支持 workbuddy、cli）",
            other.as_str()
        ))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{AccountPayload, SwitchOptions};
    use serde_json::json;

    fn input(target: Target) -> SwitchInput {
        SwitchInput {
            target,
            account: serde_json::from_value(json!({
                "id": "acc_1",
                "variant": "cn",
                "accessToken": "fake-access-token-value",
                "raw": {"account": {"uid": "uid-1"}}
            }))
            .expect("payload"),
            options: SwitchOptions::default(),
        }
    }

    #[test]
    fn unimplemented_targets_are_not_supported() {
        for target in [Target::Ide, Target::Vscode, Target::Jetbrains, Target::All] {
            let error = dispatch(&input(target), &|_, _| {}).unwrap_err();
            assert_eq!(error.code, code::NOT_SUPPORTED, "{}", target.as_str());
            assert!(error.message.contains(target.as_str()));
        }
    }

    #[test]
    fn account_payload_is_deserializable_for_tests() {
        let account: AccountPayload = serde_json::from_value(json!({
            "id": "a",
            "accessToken": "t"
        }))
        .unwrap();
        assert_eq!(account.id, "a");
    }
}
