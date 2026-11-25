//! CodeBuddy 桌面 IDE 切号（CN / 国际版双档位）。
//!
//! 实现方式与上游 `codebuddy_cn_ide::switch_account` / `codebuddy_ide::switch_account` 同序
//! （**校验 → 关进程 → 注入 secret → 重开**），区别只在账号来源：
//!
//! - 账号对象由请求体构造（[`crate::model::AccountPayload::to_core_account`]），
//!   **不**调用 core 里 `account::find_account/load_accounts` 的入口，也不碰
//!   `~/.wb-switch/accounts.json`；
//! - 会话 JSON 用 core 的格式函数（`codebuddy_cn_ide::build_session_json` /
//!   `codebuddy_ide::build_session_json`，都只吃一个 account Value），
//!   Safe Storage 写入用 `vscode_cn_inject::inject_secret_for`（Windows 下即
//!   Local State + DPAPI + AES-256-GCM 的 Chromium `v10` 方案）；
//! - 写前把既有 secret 明文留在**内存**里做还原点（不写任何备份文件）。

use std::path::PathBuf;
use std::sync::Arc;

use serde_json::{json, Value};

use wb_switch_core::modules::vscode_cn_inject::{self, CodeBuddyIdeFlavor};
use wb_switch_core::modules::{codebuddy_cn_ide, codebuddy_ide};

use crate::model::{AccountPayload, SwitchInput};
use crate::switch::client::{ClientControl, IdeControl, PrepareError};
use crate::switch::RunError;

/// 机型相关依赖：数据目录覆盖（测试沙箱）+ 进程控制（测试注入假实现）。
pub struct Deps {
    /// 覆盖 IDE 用户数据目录；`None` = 按平台默认解析。
    pub data_dir: Option<PathBuf>,
    pub control: Arc<dyn ClientControl>,
}

impl Deps {
    /// 生产依赖：默认数据目录 + 真实进程控制。
    pub fn production(flavor: CodeBuddyIdeFlavor) -> Self {
        Self {
            data_dir: None,
            control: Arc::new(IdeControl::new(flavor)),
        }
    }
}

/// 档位 → IDE 档位：国内版写 CN IDE，国际版写国际版 IDE（与上游一致）。
pub fn flavor_for_variant(
    variant: wb_switch_core::modules::variant::WbVariant,
) -> CodeBuddyIdeFlavor {
    match variant {
        wb_switch_core::modules::variant::WbVariant::Cn => CodeBuddyIdeFlavor::Cn,
        wb_switch_core::modules::variant::WbVariant::Ai => CodeBuddyIdeFlavor::Intl,
    }
}

/// 账号档位 → IDE 档位。
pub fn flavor_for(account: &AccountPayload) -> CodeBuddyIdeFlavor {
    flavor_for_variant(account.variant())
}

/// 默认依赖入口（生产路径）。
pub fn run(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    let deps = Deps::production(flavor_for(&input.account));
    run_with(input, progress, &deps)
}

/// 可注入依赖的入口（测试走这条）。
pub fn run_with(
    input: &SwitchInput,
    progress: &dyn Fn(u32, &str),
    deps: &Deps,
) -> Result<Value, RunError> {
    let flavor = flavor_for(&input.account);
    let target = flavor.target();
    let restart = input.options.restart_enabled();

    // ① 校验目标：数据目录不存在时不该先关掉用户的 IDE。
    let data_dir = match &deps.data_dir {
        Some(dir) => dir.clone(),
        None => vscode_cn_inject::codebuddy_ide_data_dir(flavor).ok_or_else(|| {
            RunError::client_not_installed(format!(
                "无法定位 {} 用户数据目录（当前平台不支持或未安装）",
                flavor.product_label()
            ))
        })?,
    };
    if !data_dir.is_dir() {
        return Err(RunError::client_not_installed(format!(
            "未找到 {} 用户数据目录（{}）。请先手动打开并登录一次 {}，或确认账号档位（cn/ai）与已安装的 IDE 一致",
            flavor.product_label(),
            data_dir.display(),
            flavor.product_label()
        ))
        .with_details(json!({
            "flavor": flavor_label(flavor),
            "dataDir": data_dir.to_string_lossy(),
            "hint": "国内版账号对应 CodeBuddy CN，国际版账号对应 CodeBuddy",
        })));
    }

    // ② 关闭决策 + 执行（运行中且 restart=false → 直接报错，不写文件）。
    progress(15, "正在检查 IDE 运行状态…");
    let prepared = deps.control.prepare(restart).map_err(|error| {
        prepare_error(error, "CodeBuddy IDE", &data_dir)
    })?;

    // ③ 内存还原点：既有 secret 明文（不落盘）。
    let previous = crate::switch::read_existing_secret(target, &data_dir).map_err(|error| {
        RunError::client_state_error(format!("读取 CodeBuddy IDE 既有登录态失败：{error}"))
            .with_details(json!({ "dataDir": data_dir.to_string_lossy() }))
    })?;

    // ④ 构造会话（core 的格式函数，入参驱动）。
    let account = input.account.to_core_account();
    let session = match flavor {
        CodeBuddyIdeFlavor::Cn => codebuddy_cn_ide::build_session_json(&account),
        CodeBuddyIdeFlavor::Intl => codebuddy_ide::build_session_json(&account),
    };

    // ⑤ 注入 + 写后校验。
    progress(50, "正在写入 IDE 登录态…");
    let db_path = vscode_cn_inject::inject_secret_for(target, &session, Some(&data_dir))
        .map_err(|error| inject_error(error, flavor, &data_dir))?;
    let read_back = crate::switch::read_existing_secret(target, &data_dir)
        .map_err(|error| RunError::io_error(format!("读取写后的 IDE 登录态失败：{error}")))?;
    if read_back.as_deref() != Some(session.as_str()) {
        restore_previous(target, &data_dir, previous.as_deref());
        return Err(RunError::io_error(
            "IDE 登录态写后校验失败（解密结果与写入内容不一致），已回滚为原值",
        )
        .with_details(json!({ "dbPath": db_path.to_string_lossy() })));
    }

    // ⑥ 重开（仅当本次由我们关掉）。
    let mut restarted = false;
    let mut relaunch_error: Option<String> = None;
    if prepared.closed {
        progress(85, "正在重新打开 CodeBuddy IDE…");
        match deps.control.relaunch() {
            Ok(()) => restarted = true,
            Err(error) => relaunch_error = Some(error),
        }
    }

    progress(100, "CodeBuddy IDE 登录态已更新");
    Ok(json!({
        "ok": true,
        "target": "ide",
        "flavor": flavor_label(flavor),
        "variant": input.account.variant().as_str(),
        "uidMasked": input.account.uid_masked(),
        "nickname": input.account.nickname.clone().unwrap_or_default(),
        "dataDir": data_dir.to_string_lossy(),
        "dbPath": db_path.to_string_lossy(),
        "secretKey": target.secret_key,
        "restart": restart,
        "closedByUs": prepared.closed,
        "restarted": restarted,
        "relaunchError": relaunch_error,
        // 写入前的既有会话是否存在于内存还原点（不落盘，仅报告）。
        "backup": { "kind": "in-memory", "previousPresent": previous.is_some() },
        "restartRequired": !restart || (prepared.closed && !restarted),
    }))
}

fn flavor_label(flavor: CodeBuddyIdeFlavor) -> &'static str {
    match flavor {
        CodeBuddyIdeFlavor::Cn => "cn",
        CodeBuddyIdeFlavor::Intl => "intl",
    }
}

fn prepare_error(error: PrepareError, label: &str, data_dir: &std::path::Path) -> RunError {
    match error {
        PrepareError::Running => RunError::client_running(format!(
                "检测到 {label} 正在运行（{}）。请勾选重启，或先完全退出 {label} 后再切换，否则写入会被客户端覆盖",
                data_dir.display()
            ),
        )
        .with_details(json!({ "stage": "prepare", "reason": "running" })),
        PrepareError::Close(message) => {
            RunError::process_error(format!("关闭 {label} 失败：{message}"))
                .with_details(json!({ "stage": "close" }))
        }
    }
}

fn inject_error(
    error: String,
    flavor: CodeBuddyIdeFlavor,
    data_dir: &std::path::Path,
) -> RunError {
    let lower = error.to_ascii_lowercase();
    if lower.contains("local state") || lower.contains("dpapi") || lower.contains("safe storage") {
        return RunError::client_state_error(format!(
            "写入 {} 登录态失败：{error}。请先手动打开并登录一次 {}，让系统生成 Safe Storage 密钥后再试",
            flavor.product_label(),
            flavor.product_label()
        ))
        .with_details(json!({
            "stage": "inject",
            "dataDir": data_dir.to_string_lossy(),
            "hint": "Local State 缺失时无法取得 Chromium Safe Storage 密钥",
        }));
    }
    RunError::io_error(format!(
        "写入 {} 登录态失败：{error}",
        flavor.product_label()
    ))
    .with_details(json!({ "stage": "inject" }))
}

/// best-effort 回滚：把写入前的明文重新注入（没有旧值就什么都不做）。
fn restore_previous(
    target: &wb_switch_core::modules::vscode_cn_inject::VscodeSafeStorageTarget,
    data_dir: &std::path::Path,
    previous: Option<&str>,
) {
    if let Some(previous) = previous {
        let _ = vscode_cn_inject::inject_secret_for(target, previous, Some(data_dir));
    }
}
