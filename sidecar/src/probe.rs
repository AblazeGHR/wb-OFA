//! 客户端探测：WorkBuddy / CodeBuddy IDE / CodeBuddy CLI / VS Code 插件 / JetBrains。
//!
//! 原则：
//! - 只读、无副作用：不解密 secret（会触发钥匙串授权）、不写任何文件、不杀进程；
//! - 只做便宜的探测：不走注册表/全盘扫描的路径解析，改为「缓存路径 + 默认安装路径 +
//!   登录态文件存在性」三者组合，避免 `/clients` 变成秒级接口；
//! - 各目标并行探测（每个目标内部会起 `tasklist` / PowerShell 子进程，串起来太慢）；
//! - 对外只给掩码后的 uid，不给 token、不给完整 uid。

use serde::Serialize;
use serde_json::{json, Value};

use wb_switch_core::modules::config;
use wb_switch_core::modules::variant::WbVariant;
use wb_switch_core::modules::{auth_file, codebuddy_cli, codebuddy_ide, jetbrains, process, vscode_ext};

use crate::logging;
use crate::model::{mask_uid, Target};

/// 单个客户端探测结果（`API_CONTRACT.md` §3 `/api/clients` 的字段 + 扩展明细）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClientInfo {
    pub target: &'static str,
    pub installed: bool,
    pub running: bool,
    /// OFA 账号 id：客户端本地只记录自己的 uid / 旧应用 id，无法可靠映射，故恒为 `null`。
    pub account_id: Option<String>,
    pub version: Option<String>,
    /// 本里程碑是否支持对该客户端切号（不支持时 `POST /switch` 返回 `not_supported`）。
    pub supported: bool,
    pub detail: Value,
}

impl ClientInfo {
    fn new(target: Target, supported: bool) -> Self {
        Self {
            target: target.as_str(),
            installed: false,
            running: false,
            account_id: None,
            version: None,
            supported,
            detail: json!({}),
        }
    }

    fn unavailable(target: &'static str, reason: &str) -> Self {
        Self {
            target,
            installed: false,
            running: false,
            account_id: None,
            version: None,
            supported: false,
            detail: json!({ "error": reason }),
        }
    }

    fn with_detail(mut self, detail: Value) -> Self {
        self.detail = detail;
        self
    }
}

/// `/clients` 响应体。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClientsReport {
    pub clients: Vec<ClientInfo>,
    pub probed_at: String,
}

/// 可注入的探测器（生产用 [`DefaultProbe`]，测试注入固定结果）。
pub trait ClientsProbe: Send + Sync {
    fn probe(&self) -> ClientsReport;
}

/// 真实探测器。
#[derive(Debug, Default, Clone, Copy)]
pub struct DefaultProbe;

impl ClientsProbe for DefaultProbe {
    fn probe(&self) -> ClientsReport {
        probe_all()
    }
}

/// 并行探测全部目标。
pub fn probe_all() -> ClientsReport {
    let probes: [(&'static str, fn() -> ClientInfo); 5] = [
        (Target::Workbuddy.as_str(), probe_workbuddy),
        (Target::Ide.as_str(), probe_ide),
        (Target::Cli.as_str(), probe_cli),
        (Target::Vscode.as_str(), probe_vscode),
        (Target::Jetbrains.as_str(), probe_jetbrains),
    ];
    let clients = std::thread::scope(|scope| {
        let handles: Vec<_> = probes
            .iter()
            .map(|(target, probe)| {
                let target = *target;
                scope.spawn(move || {
                    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(probe)) {
                        Ok(info) => info,
                        Err(_) => {
                            logging::warn(&format!("探测 {target} 时发生异常，按不可用处理"));
                            ClientInfo::unavailable(target, "探测过程异常")
                        }
                    }
                })
            })
            .collect();
        handles
            .into_iter()
            .zip(probes.iter())
            .map(|(handle, (target, _))| {
                handle
                    .join()
                    .unwrap_or_else(|_| ClientInfo::unavailable(target, "探测线程异常"))
            })
            .collect::<Vec<ClientInfo>>()
    });
    ClientsReport {
        clients,
        probed_at: logging::now_iso(),
    }
}

/// WorkBuddy 桌面端：两档位分别探测后聚合。
fn probe_workbuddy() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Workbuddy, Target::Workbuddy.implemented());
    let mut variants = Vec::new();
    for variant in WbVariant::ALL {
        let auth_path = auth_file::auth_file_path(variant);
        let app_path = config::load_workbuddy_exe_cache(variant)
            .filter(|path| path.is_file())
            .unwrap_or_else(|| process::windows_default_app_path(variant));
        let running = process::is_workbuddy_running(variant);
        let auth = auth_file::read_auth_file(variant);
        let logged_in = auth
            .as_ref()
            .and_then(|root| root.get("auth"))
            .and_then(|auth| auth.get("accessToken"))
            .is_some_and(|token| match token {
                Value::String(text) => !text.trim().is_empty(),
                Value::Object(_) => true, // 5.6 起的加密信封
                _ => false,
            });
        let uid = auth
            .as_ref()
            .and_then(|root| root.get("account"))
            .and_then(|account| account.get("uid"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let installed = app_path.is_file() || auth_path.is_file() || running;
        info.installed |= installed;
        info.running |= running;
        variants.push(json!({
            "variant": variant.as_str(),
            "installed": installed,
            "running": running,
            "loggedIn": logged_in,
            "uidMasked": mask_uid(uid),
            "authFile": auth_path.to_string_lossy(),
            "appPath": app_path.to_string_lossy(),
        }));
    }
    info.with_detail(json!({ "variants": variants }))
}

/// CodeBuddy IDE：只做「缓存/默认路径存在 + 进程存在」的便宜判定。
fn probe_ide() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Ide, Target::Ide.implemented());
    let app_path = config::load_codebuddy_ide_app_cache().filter(|path| path.is_file());
    info.running = codebuddy_ide::is_codebuddy_ide_running();
    info.installed = app_path.is_some() || info.running;
    info.with_detail(json!({
        "appPath": app_path.map(|path| path.to_string_lossy().to_string()),
        "note": "切号未实现（POST /switch 返回 not_supported）",
    }))
}

/// CodeBuddy CLI：配置目录 + `settings.json` 认证 + 会话心跳。
fn probe_cli() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Cli, Target::Cli.implemented());
    let settings_path = crate::switch::cli::settings_path();
    let config_dir = settings_path.parent().map(|path| path.to_path_buf());
    info.installed = config_dir.as_ref().is_some_and(|dir| dir.is_dir());
    info.running = codebuddy_cli::has_live_session(config::now_ms());
    let settings = std::fs::read_to_string(&settings_path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    let env = settings.as_ref().and_then(|value| value.get("env"));
    let logged_in = env
        .and_then(|env| env.get("CODEBUDDY_AUTH_TOKEN"))
        .and_then(Value::as_str)
        .is_some_and(|token| !token.trim().is_empty());
    let region = env
        .and_then(|env| env.get("CODEBUDDY_INTERNET_ENVIRONMENT"))
        .and_then(Value::as_str)
        .map(str::to_string);
    info.with_detail(json!({
        "settingsPath": settings_path.to_string_lossy(),
        "loggedIn": logged_in,
        "region": region,
        "note": if cfg!(windows) {
            "Windows 走 settings.json env 认证"
        } else {
            "非 Windows 未实现（POST /switch 返回 not_supported）"
        },
    }))
}

/// VS Code 插件：数据目录 + state.vscdb + 进程。
fn probe_vscode() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Vscode, Target::Vscode.implemented());
    let db_path = vscode_ext::vscode_ext_state_db_path();
    let db_exists = db_path.as_ref().is_some_and(|path| path.is_file());
    info.running = vscode_ext::is_vscode_running();
    // state.vscdb 只在扩展写过东西后才存在，作为「插件装过」的保守判据。
    info.installed = db_exists || info.running;
    info.with_detail(json!({
        "stateDb": db_path.map(|path| path.to_string_lossy().to_string()),
        "dbExists": db_exists,
        "note": "切号未实现（POST /switch 返回 not_supported）",
    }))
}

/// JetBrains：core 没有暴露「是否在运行」的公开探测，这里只报配置根是否存在。
fn probe_jetbrains() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Jetbrains, Target::Jetbrains.implemented());
    let root = jetbrains::jetbrains_config_root();
    info.installed = root.as_ref().is_some_and(|path| path.is_dir());
    info.with_detail(json!({
        "configRoot": root.map(|path| path.to_string_lossy().to_string()),
        "runningKnown": false,
        "note": "core 未暴露 JetBrains 运行态探测；切号未实现（POST /switch 返回 not_supported）",
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn probe_returns_all_five_targets_in_stable_order() {
        let report = probe_all();
        let targets: Vec<&str> = report.clients.iter().map(|client| client.target).collect();
        assert_eq!(
            targets,
            vec!["workbuddy", "ide", "cli", "vscode", "jetbrains"]
        );
        assert!(!report.probed_at.is_empty());
    }

    #[test]
    fn only_workbuddy_and_cli_are_supported() {
        let report = probe_all();
        for client in &report.clients {
            match client.target {
                "workbuddy" => assert!(client.supported),
                "cli" => assert_eq!(client.supported, cfg!(windows)),
                _ => assert!(!client.supported, "{} 不应标记为支持", client.target),
            }
        }
    }

    #[test]
    fn serialized_report_uses_camel_case_and_never_leaks_tokens() {
        let report = probe_all();
        let text = serde_json::to_string(&report).unwrap();
        assert!(text.contains("\"probedAt\""));
        assert!(text.contains("\"accountId\":null"));
        assert!(!text.contains("accessToken"));
        assert!(!text.contains("refreshToken"));
    }
}
