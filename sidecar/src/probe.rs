//! 客户端探测：WorkBuddy / CodeBuddy IDE / CodeBuddy CLI / VS Code 插件 / JetBrains。
//!
//! 原则：
//! - 只读、无副作用：不解密 secret（会触发钥匙串授权）、不写任何文件、不关不启进程；
//!   判断「扩展是否登录」只用 `has_secret_row_for`（只查 key 是否存在）；
//! - 只做便宜的探测：不走注册表/全盘扫描的路径解析，改为「登录态文件 + 默认安装路径 +
//!   进程列表」三者组合，避免 `/clients` 变成秒级接口；
//! - 各目标并行探测（每个目标内部可能起 `tasklist` 子进程，串起来太慢）；
//! - 对外只给掩码后的 uid，不给 token、不给完整 uid。

use std::path::{Path, PathBuf};

use serde::Serialize;
use serde_json::{json, Value};

use wb_switch_core::modules::config;
use wb_switch_core::modules::variant::WbVariant;
use wb_switch_core::modules::{auth_file, codebuddy_cli, codebuddy_ide, process, vscode_cn_inject};

use crate::logging;
use crate::model::{mask_uid, Target};
use crate::switch::{client, jetbrains, vscode};

/// 单个客户端探测结果（`API_CONTRACT.md` §3 `/api/clients` 的字段 + 扩展明细）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClientInfo {
    pub target: &'static str,
    pub installed: bool,
    pub running: bool,
    /// `running` 是否可信：平台不支持进程探测时为 `false`（此时 `running` 只代表「未知」）。
    pub running_known: bool,
    /// OFA 账号 id：客户端本地只记录自己的 uid，无法可靠映射到 OFA id，故恒为 `null`。
    pub account_id: Option<String>,
    /// 客户端版本（能便宜拿到才给，拿不到为 `null`）。
    pub version: Option<String>,
    /// 当前平台是否支持对该客户端切号。
    pub supported: bool,
    pub detail: Value,
}

impl ClientInfo {
    fn new(target: Target) -> Self {
        Self {
            target: target.as_str(),
            installed: false,
            running: false,
            running_known: true,
            account_id: None,
            version: None,
            supported: target.implemented(),
            detail: json!({}),
        }
    }

    fn unavailable(target: &'static str, reason: &str) -> Self {
        Self {
            target,
            installed: false,
            running: false,
            running_known: false,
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

// ---------------------------------------------------------------------------
// WorkBuddy
// ---------------------------------------------------------------------------

fn probe_workbuddy() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Workbuddy);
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
        let (version, source) = electron_version(&electron_candidates(&[
            "WorkBuddy", "WorkBuddyAI",
        ]));
        if info.version.is_none() {
            info.version = version.clone();
        }
        variants.push(json!({
            "variant": variant.as_str(),
            "installed": installed,
            "running": running,
            "loggedIn": logged_in,
            "uidMasked": mask_uid(uid),
            "authFile": auth_path.to_string_lossy(),
            "appPath": app_path.to_string_lossy(),
            "version": version,
            "versionSource": source,
        }));
    }
    info.with_detail(json!({ "variants": variants }))
}

// ---------------------------------------------------------------------------
// CodeBuddy IDE（CN / 国际版）
// ---------------------------------------------------------------------------

fn probe_ide() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Ide);
    let mut flavors = Vec::new();
    for flavor in [
        vscode_cn_inject::CodeBuddyIdeFlavor::Cn,
        vscode_cn_inject::CodeBuddyIdeFlavor::Intl,
    ] {
        let data_dir = vscode_cn_inject::codebuddy_ide_data_dir(flavor);
        let db_path = vscode_cn_inject::state_db_path_for(flavor.target());
        let db_exists = db_path.as_ref().is_some_and(|path| path.is_file());
        let logged_in = vscode_cn_inject::has_secret_row_for(flavor.target(), None).unwrap_or(false);
        let running = match flavor {
            vscode_cn_inject::CodeBuddyIdeFlavor::Cn => {
                wb_switch_core::modules::codebuddy_cn_ide::is_codebuddy_cn_running()
            }
            vscode_cn_inject::CodeBuddyIdeFlavor::Intl => codebuddy_ide::is_codebuddy_ide_running(),
        };
        let installed = data_dir.as_ref().is_some_and(|dir| dir.is_dir()) || db_exists || running;
        info.installed |= installed;
        info.running |= running;
        let label = match flavor {
            vscode_cn_inject::CodeBuddyIdeFlavor::Cn => "cn",
            vscode_cn_inject::CodeBuddyIdeFlavor::Intl => "intl",
        };
        let (version, source) = electron_version(&electron_candidates(&[
            "CodeBuddy CN",
            "CodeBuddy",
        ]));
        if info.version.is_none() {
            info.version = version.clone();
        }
        flavors.push(json!({
            "flavor": label,
            "product": flavor.product_label(),
            "dataDir": data_dir.map(|dir| dir.to_string_lossy().to_string()),
            "dbPath": db_path.map(|path| path.to_string_lossy().to_string()),
            "dbExists": db_exists,
            "loggedIn": logged_in,
            "running": running,
            "installed": installed,
            "secretKey": flavor.secret_key(),
            "version": version,
            "versionSource": source,
        }));
    }
    info.with_detail(json!({
        "flavors": flavors,
        "note": "国内版账号写 CodeBuddy CN，国际版账号写 CodeBuddy",
    }))
}

// ---------------------------------------------------------------------------
// CodeBuddy CLI
// ---------------------------------------------------------------------------

fn probe_cli() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Cli);
    let settings_path = crate::switch::cli::settings_path();
    let config_dir = settings_path.parent().map(Path::to_path_buf);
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
        // CLI 版本没有便宜的本地来源（`~/.codebuddy` 下无版本清单），不猜。
        "versionSource": "unknown",
        "note": if cfg!(windows) {
            "Windows 走 settings.json env 认证"
        } else {
            "非 Windows 未实现（POST /switch 返回 not_supported）"
        },
    }))
}

// ---------------------------------------------------------------------------
// VS Code 插件
// ---------------------------------------------------------------------------

fn probe_vscode() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Vscode);
    let data_dir = vscode::vscode_data_dir();
    let db_path = vscode_cn_inject::state_db_path_for(&vscode::VSCODE_TARGET);
    let db_exists = db_path.as_ref().is_some_and(|path| path.is_file());
    let logged_in = vscode_cn_inject::has_secret_row_for(&vscode::VSCODE_TARGET, None).unwrap_or(false);
    info.running = wb_switch_core::modules::vscode_ext::is_vscode_running();
    // 数据目录存在 = 装过 VS Code；插件登录态由 secret 行表达（不建目录、不解密）。
    info.installed = data_dir.as_ref().is_some_and(|dir| dir.is_dir());
    let (version, source) = electron_version(&electron_candidates(&["Microsoft VS Code"]));
    info.version = version.clone();
    info.with_detail(json!({
        "dataDir": data_dir.map(|dir| dir.to_string_lossy().to_string()),
        "stateDb": db_path.map(|path| path.to_string_lossy().to_string()),
        "dbExists": db_exists,
        "loggedIn": logged_in,
        "secretKey": vscode::VSCODE_TARGET.secret_key,
        "version": version,
        "versionSource": source,
    }))
}

// ---------------------------------------------------------------------------
// JetBrains
// ---------------------------------------------------------------------------

fn probe_jetbrains() -> ClientInfo {
    let mut info = ClientInfo::new(Target::Jetbrains);
    let root = jetbrains::config_root();
    let targets = root
        .as_deref()
        .map(jetbrains::list_targets)
        .unwrap_or_default();
    let instances = client::jetbrains_instances();
    info.running = !instances.is_empty();
    info.installed = root.as_ref().is_some_and(|path| path.is_dir());

    let mut rows = Vec::new();
    for target in &targets {
        let logged_in = jetbrains::read_secret(&target.config_dir)
            .ok()
            .flatten()
            .is_some();
        let running = instances
            .iter()
            .any(|instance| instance.config_dir.as_deref() == Some(target.name.as_str()));
        rows.push(json!({
            "configDir": target.name,
            "secretPath": target
                .config_dir
                .join("options/secret-storage.xml")
                .to_string_lossy(),
            "loggedIn": logged_in,
            "running": running,
            "version": version_from_config_dir_name(&target.name),
        }));
    }
    info.version = rows
        .first()
        .and_then(|row| row.get("version"))
        .and_then(Value::as_str)
        .map(str::to_string);
    info.with_detail(json!({
        "configRoot": root.map(|path| path.to_string_lossy().to_string()),
        "pluginInstalled": !targets.is_empty(),
        "targets": rows,
        "runningProcesses": instances
            .iter()
            .map(|instance| json!({
                "pid": instance.pid,
                "configDir": instance.config_dir,
                "exe": instance.exe.as_ref().map(|path| path.to_string_lossy().to_string()),
            }))
            .collect::<Vec<Value>>(),
        "versionSource": "config-dir-name",
    }))
}

/// `IntelliJIdea2025.3` → `2025.3`。
fn version_from_config_dir_name(name: &str) -> Option<String> {
    let tail: String = name
        .chars()
        .rev()
        .take_while(|character| character.is_ascii_digit() || *character == '.')
        .collect();
    if tail.is_empty() {
        return None;
    }
    let version: String = tail.chars().rev().collect();
    Some(version)
}

// ---------------------------------------------------------------------------
// 版本探测助手
// ---------------------------------------------------------------------------

/// 常见安装根候选：`%LOCALAPPDATA%\Programs\<name>` / `%PROGRAMFILES%\<name>` /
/// `%PROGRAMFILES(X86)%\<name>`（Windows），macOS/Linux 走 `/Applications` 与常见前缀。
fn electron_candidates(names: &[&str]) -> Vec<PathBuf> {
    let mut roots = Vec::new();
    #[cfg(target_os = "windows")]
    {
        let bases: Vec<PathBuf> = ["LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"]
            .iter()
            .filter_map(|key| std::env::var_os(key).map(PathBuf::from))
            .collect();
        for base in bases {
            for name in names {
                roots.push(base.join(name));
                // 用户级安装常见 `<base>\Programs\<name>`
                roots.push(base.join("Programs").join(name));
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        for name in names {
            roots.push(PathBuf::from("/Applications").join(format!("{name}.app/Contents/Resources")));
        }
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        for name in names {
            roots.push(PathBuf::from("/opt").join(name.to_lowercase().replace(' ', "-")));
        }
    }
    roots
}

/// 从候选安装根里读 Electron 的 `resources/app/package.json#version`。
///
/// 返回 `(version, source)`：`source` 说明版本从哪来（排查用），拿不到时是 `(None, "unknown")`。
fn electron_version(roots: &[PathBuf]) -> (Option<String>, &'static str) {
    for root in roots {
        let package = root.join("resources").join("app").join("package.json");
        if let Some(version) = read_package_version(&package) {
            return (Some(version), "package.json");
        }
        // 某些安装形态把 package.json 直接放在安装根下。
        let package = root.join("package.json");
        if let Some(version) = read_package_version(&package) {
            return (Some(version), "package.json");
        }
    }
    (None, "unknown")
}

fn read_package_version(path: &Path) -> Option<String> {
    if !path.is_file() {
        return None;
    }
    let text = std::fs::read_to_string(path).ok()?;
    let value: Value = serde_json::from_str(&text).ok()?;
    value
        .get("version")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|version| !version.is_empty())
        .map(str::to_string)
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
    fn supported_flag_follows_target_matrix() {
        let report = probe_all();
        for client in &report.clients {
            let target = Target::parse(client.target).expect("已知 target");
            assert_eq!(client.supported, target.implemented(), "{}", client.target);
        }
    }

    #[test]
    fn running_known_is_true_for_every_target_on_windows() {
        let report = probe_all();
        for client in &report.clients {
            assert_eq!(client.running_known, cfg!(windows), "{}", client.target);
        }
    }

    #[test]
    fn serialized_report_uses_camel_case_and_never_leaks_tokens() {
        let report = probe_all();
        let text = serde_json::to_string(&report).unwrap();
        assert!(text.contains("\"probedAt\""));
        assert!(text.contains("\"runningKnown\""));
        assert!(text.contains("\"accountId\":null"));
        // secret key 名字里含 "accessToken"（那是键名，不是凭据），这里只断言没有凭据字段。
        assert!(!text.contains("\"accessToken\":"));
        assert!(!text.contains("\"refreshToken\":"));
    }

    #[test]
    fn version_from_config_dir_name_extracts_tail_version() {
        assert_eq!(
            version_from_config_dir_name("IntelliJIdea2025.3").as_deref(),
            Some("2025.3")
        );
        assert_eq!(
            version_from_config_dir_name("PyCharmCE2024.1").as_deref(),
            Some("2024.1")
        );
        assert_eq!(version_from_config_dir_name("IntelliJIdea"), None);
    }

    #[test]
    fn package_version_reader_rejects_broken_json() {
        let dir = std::env::temp_dir().join(format!(
            "ofa-sidecar-version-probe-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let package = dir.join("package.json");
        std::fs::write(&package, "{\"version\": \"5.5.3\"}").unwrap();
        assert_eq!(read_package_version(&package).as_deref(), Some("5.5.3"));
        std::fs::write(&package, "not json").unwrap();
        assert_eq!(read_package_version(&package), None);
        std::fs::write(&package, "{\"name\": \"x\"}").unwrap();
        assert_eq!(read_package_version(&package), None);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
