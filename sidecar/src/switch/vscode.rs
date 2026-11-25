//! VS Code（CodeBuddy 扩展）切号。
//!
//! 与上游 `vscode_ext::switch_account` 同序：**校验 → 关编辑器（采集窗口快照）→ 注入
//! secret → 重开**。差异同样只在账号来源（请求体，而非 `~/.wb-switch/accounts.json`）。
//!
//! 复用点：
//! - 会话 JSON：`vscode_ext::build_ext_session_json(acc, existing)`（入参驱动，含
//!   「已登录则 merge、未登录则新建完整载荷」两种形态）；
//! - 关闭/重开：`vscode_ext::{is_vscode_running, close_vscode_for_switch, relaunch_closed_editor}`
//!   （关闭超时只报错、绝不强杀）；
//! - Safe Storage 写入：`vscode_cn_inject::inject_secret_for`。
//!
//! 目标描述符（数据目录 / secret key）与上游私有的 `VSCODE_TARGET` 完全一致，按同一格式
//! 在本 crate 复刻（MIT，见 sidecar/README 的归属说明）。

use std::path::PathBuf;
use std::sync::Arc;

use serde_json::{json, Value};

use wb_switch_core::modules::vscode_cn_inject::{
    self, VscodeSafeStorageTarget, SECRET_EXTENSION_ID,
};
use wb_switch_core::modules::vscode_ext;

use crate::model::SwitchInput;
use crate::switch::client::{ClientControl, PrepareError, VscodeControl};
use crate::switch::RunError;

/// VS Code 扩展在 `state.vscdb` 里的 secret key（与上游 `VSCODE_TARGET` 相同）。
const VSCODE_SECRET_KEY: &str = "Tencent-Cloud.coding-copilot.new.accessToken";

/// VS Code 目标描述符（复刻上游私有常量；格式一致）。
pub const VSCODE_TARGET: VscodeSafeStorageTarget = VscodeSafeStorageTarget {
    data_dir_resolver: vscode_data_dir,
    display_name: "VS Code",
    secret_item_prefix_extension_id: SECRET_EXTENSION_ID,
    secret_key: VSCODE_SECRET_KEY,
    macos_keychain_service: "Code Safe Storage",
    linux_secret_tool_app_names: &["Code", "code"],
};

/// VS Code 用户数据目录：Windows `%APPDATA%\Code`、macOS
/// `~/Library/Application Support/Code`、Linux `$XDG_CONFIG_HOME/Code`。
pub fn vscode_data_dir() -> Option<PathBuf> {
    #[cfg(target_os = "macos")]
    {
        Some(wb_switch_core::modules::config::home_dir().join("Library/Application Support/Code"))
    }
    #[cfg(target_os = "windows")]
    {
        dirs::data_dir().map(|dir| dir.join("Code"))
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        dirs::config_dir().map(|dir| dir.join("Code"))
    }
}

/// 机型相关依赖：数据目录覆盖（测试沙箱）+ 进程控制（测试注入假实现）。
pub struct Deps {
    pub data_dir: Option<PathBuf>,
    pub control: Arc<dyn ClientControl>,
}

impl Deps {
    pub fn production() -> Self {
        Self {
            data_dir: None,
            control: Arc::new(VscodeControl::new()),
        }
    }
}

/// 生产入口。
pub fn run(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    run_with(input, progress, &Deps::production())
}

/// 可注入依赖的入口。
pub fn run_with(
    input: &SwitchInput,
    progress: &dyn Fn(u32, &str),
    deps: &Deps,
) -> Result<Value, RunError> {
    let restart = input.options.restart_enabled();

    // ① 校验目标（先校验再关编辑器）。
    let data_dir = match &deps.data_dir {
        Some(dir) => dir.clone(),
        None => vscode_data_dir().ok_or_else(|| {
            RunError::client_not_installed("无法定位 VS Code 用户数据目录（当前平台不支持或未安装）")
        })?,
    };
    if !data_dir.is_dir() {
        return Err(RunError::client_not_installed(format!(
            "未找到 VS Code 用户数据目录（{}）。请先打开一次 VS Code 并安装 CodeBuddy 插件后重试",
            data_dir.display()
        ))
        .with_details(json!({ "dataDir": data_dir.to_string_lossy() })));
    }
    // 沙箱覆盖优先：绝不在覆盖了数据目录的调用里回落到真实 %APPDATA% 的 db。
    let db_path = match &deps.data_dir {
        Some(dir) => [
            dir.join("User").join("globalStorage").join("state.vscdb"),
            dir.join("globalStorage").join("state.vscdb"),
            dir.join("state.vscdb"),
        ]
        .into_iter()
        .find(|path| path.is_file()),
        None => vscode_cn_inject::state_db_path_for(&VSCODE_TARGET).filter(|path| path.is_file()),
    };
    let Some(db_path) = db_path else {
        return Err(RunError::client_not_installed(format!(
            "未找到 VS Code 状态数据库（{}）。请先打开一次 VS Code（无需先登录插件）后重试",
            data_dir.join("User").join("globalStorage").join("state.vscdb").display()
        ))
        .with_details(json!({ "dataDir": data_dir.to_string_lossy() })));
    };

    // ② 关闭决策 + 执行。
    progress(15, "正在检查 VS Code 运行状态…");
    let prepared = deps
        .control
        .prepare(restart)
        .map_err(|error| prepare_error(error, &data_dir))?;

    // ③ 内存还原点 + 读取既有会话（决定 merge 还是新建）。
    let previous = crate::switch::read_existing_secret(&VSCODE_TARGET, &data_dir)
        .map_err(|error| {
            RunError::client_state_error(format!("读取 VS Code 既有登录态失败：{error}"))
                .with_details(json!({ "dbPath": db_path.to_string_lossy() }))
        })?;

    // ④ 构造并注入会话。
    let account = input.account.to_core_account();
    let session = vscode_ext::build_ext_session_json(&account, previous.as_deref());
    progress(50, "正在写入 VS Code 插件登录态…");
    let written_db = vscode_cn_inject::inject_secret_for(
        &VSCODE_TARGET,
        &session,
        Some(&data_dir),
    )
    .map_err(|error| inject_error(error, &data_dir))?;
    let read_back = crate::switch::read_existing_secret(&VSCODE_TARGET, &data_dir)
        .map_err(|error| RunError::io_error(format!("读取写后的 VS Code 登录态失败：{error}")))?;
    if read_back.as_deref() != Some(session.as_str()) {
        if let Some(previous) = previous.as_deref() {
            let _ = vscode_cn_inject::inject_secret_for(&VSCODE_TARGET, previous, Some(&data_dir));
        }
        return Err(RunError::io_error(
            "VS Code 登录态写后校验失败（解密结果与写入内容不一致），已回滚为原值",
        )
        .with_details(json!({ "dbPath": written_db.to_string_lossy() })));
    }

    // ⑤ 重开（仅当本次由我们关掉）。
    let mut restarted = false;
    let mut relaunch_error: Option<String> = None;
    if prepared.closed {
        progress(85, "正在重新打开 VS Code…");
        match deps.control.relaunch() {
            Ok(()) => restarted = true,
            Err(error) => relaunch_error = Some(error),
        }
    }

    progress(100, "VS Code 插件登录态已更新");
    Ok(json!({
        "ok": true,
        "target": "vscode",
        "variant": input.account.variant().as_str(),
        "uidMasked": input.account.uid_masked(),
        "nickname": input.account.nickname.clone().unwrap_or_default(),
        "dataDir": data_dir.to_string_lossy(),
        "dbPath": written_db.to_string_lossy(),
        "secretKey": VSCODE_TARGET.secret_key,
        "restart": restart,
        "closedByUs": prepared.closed,
        "restarted": restarted,
        "relaunchError": relaunch_error,
        "existingSession": previous.is_some(),
        "backup": { "kind": "in-memory", "previousPresent": previous.is_some() },
        "restartRequired": !restart || (prepared.closed && !restarted),
    }))
}

fn prepare_error(error: PrepareError, data_dir: &std::path::Path) -> RunError {
    match error {
        PrepareError::Running => RunError::client_running(format!(
                "检测到 VS Code 正在运行（{}）。请勾选重启，或先完全退出 VS Code 后再切换，否则写入会被 VS Code 覆盖",
                data_dir.display()
            ),
        )
        .with_details(json!({ "stage": "prepare", "reason": "running" })),
        PrepareError::Close(message) => RunError::process_error(format!("关闭 VS Code 失败：{message}"))
            .with_details(json!({ "stage": "close" })),
    }
}

fn inject_error(error: String, data_dir: &std::path::Path) -> RunError {
    let lower = error.to_ascii_lowercase();
    if lower.contains("local state") || lower.contains("dpapi") || lower.contains("safe storage") {
        return RunError::client_state_error(format!(
            "写入 VS Code 插件登录态失败：{error}。请先打开一次 VS Code，让系统生成 Safe Storage 密钥后再试"
        ))
        .with_details(json!({
            "stage": "inject",
            "dataDir": data_dir.to_string_lossy(),
        }));
    }
    RunError::io_error(format!("写入 VS Code 插件登录态失败：{error}"))
        .with_details(json!({ "stage": "inject" }))
}
