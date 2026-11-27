//! 切号执行层：按 target 分派到具体实现。
//!
//! 支持矩阵（Windows 为第一优先平台）：
//!
//! | target | 实现 | 复用方式 |
//! |---|---|---|
//! | `workbuddy` | ✅ 跨平台 | `auth_file` + `process` |
//! | `ide` | ✅ Windows | `vscode_cn_inject::inject_secret_for` + core 的 session JSON 构造 |
//! | `cli` | ✅ Windows | `~/.codebuddy/settings.json` env（同上游格式） |
//! | `vscode` | ✅ Windows | `inject_secret_for` + `close_vscode_for_switch` + `build_ext_session_json` |
//! | `jetbrains` | ✅ Windows | 自实现 `secret-storage.xml`（同上游格式）+ Win32 SC_CLOSE |
//! | `all` | ✅ Windows | 按 workbuddy→ide→cli→vscode→jetbrains 扇出 |
//!
//! 约束：不读不写 `~/.wb-switch/accounts.json`；账号对象一律来自请求体；
//! 所有写入前都把旧值留在内存里做还原点，绝不写旧应用目录。

pub mod all;
pub mod cli;
pub mod client;
pub mod ide;
pub mod jetbrains;
pub mod vscode;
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

    /// 客户端正在运行且本次不允许重启（`options.restart=false`）。
    pub fn client_running(message: impl Into<String>) -> Self {
        Self::new(code::CLIENT_RUNNING, message)
    }

    /// 退出客户端登录态失败（IO / SQLite / 文件被占用）。
    pub fn logout_failed(message: impl Into<String>) -> Self {
        Self::new(code::LOGOUT_FAILED, message)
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

/// 读取客户端 `state.vscdb` 里的既有 secret。
///
/// 空库 / ItemTable 尚未初始化（`no such table`）按「没有既有值」处理——这是刚从
/// 「客户端装好但插件从未登录」的状态进入的正常形态，不是错误（上游 `read_secret_for`
/// 只在 `has_secret_row_for` 里吞这个错误，写入路径需要我们这一侧也对齐）。
pub(crate) fn read_existing_secret(
    target: &wb_switch_core::modules::vscode_cn_inject::VscodeSafeStorageTarget,
    data_dir: &std::path::Path,
) -> Result<Option<String>, String> {
    match wb_switch_core::modules::vscode_cn_inject::read_secret_for(target, Some(data_dir)) {
        Ok(value) => Ok(value),
        Err(error) if error.to_ascii_lowercase().contains("no such table") => Ok(None),
        Err(error) => Err(error),
    }
}

/// 按 target 分派（测试可直接调用，不必经过 Job 编排）。
pub fn dispatch(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    match input.target {
        Target::Workbuddy => workbuddy::run(input, progress),
        Target::Ide => platform_gate(Target::Ide, "CodeBuddy IDE", ide::run, input, progress),
        Target::Cli => cli::run(input, progress),
        Target::Vscode => {
            platform_gate(Target::Vscode, "VS Code 插件", vscode::run, input, progress)
        }
        Target::Jetbrains => platform_gate(
            Target::Jetbrains,
            "JetBrains 插件",
            jetbrains::run,
            input,
            progress,
        ),
        Target::All => platform_gate(Target::All, "target=all 扇出", all::run, input, progress),
    }
}

/// 平台闸门：非 Windows 明确报 `not_supported`（不做「静默跳过」）。
fn platform_gate(
    target: Target,
    label: &str,
    run: fn(&SwitchInput, &dyn Fn(u32, &str)) -> Result<Value, RunError>,
    input: &SwitchInput,
    progress: &dyn Fn(u32, &str),
) -> Result<Value, RunError> {
    if !target.implemented() {
        return Err(RunError::not_supported(format!(
            "{label}（target={}）目前只在 Windows 实现；当前平台返回 not_supported",
            target.as_str()
        )));
    }
    run(input, progress)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::AccountPayload;
    use serde_json::json;

    #[cfg(not(windows))]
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
    fn windows_supports_every_target() {
        assert!(Target::Workbuddy.implemented());
        assert_eq!(Target::Ide.implemented(), cfg!(windows));
        assert_eq!(Target::Vscode.implemented(), cfg!(windows));
        assert_eq!(Target::Jetbrains.implemented(), cfg!(windows));
        assert_eq!(Target::All.implemented(), cfg!(windows));
        assert_eq!(Target::Cli.implemented(), cfg!(windows));
    }

    #[cfg(not(windows))]
    #[test]
    fn non_windows_targets_report_not_supported_explicitly() {
        for target in [Target::Ide, Target::Vscode, Target::Jetbrains, Target::All] {
            let error = dispatch(&input(target), &|_, _| {}).unwrap_err();
            assert_eq!(error.code, code::NOT_SUPPORTED);
            assert!(error.message.contains("Windows"), "{}", error.message);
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
