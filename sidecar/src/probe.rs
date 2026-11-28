//! 客户端探测：WorkBuddy / CodeBuddy IDE / CodeBuddy CLI / VS Code 插件 / JetBrains。
//!
//! 原则：
//! - 只读、无副作用：不解密 secret（会触发钥匙串授权）、不写任何文件、不关不启进程；
//!   判断「扩展是否登录」只用 `has_secret_row_for`（只查 key 是否存在）；
//! - 只做便宜的探测：不走注册表/全盘扫描的路径解析，改为「登录态文件 + 默认安装路径 +
//!   进程列表」三者组合，避免 `/clients` 变成秒级接口；
//! - 各目标并行探测（每个目标内部可能起 `tasklist` 子进程，串起来太慢）；
//! - 对外只给掩码后的 uid 与 `sha256("{variant}:{uid}")` 指纹（`accounts`），
//!   不给 token、不给完整 uid。

use std::path::{Path, PathBuf};
use std::time::SystemTime;

use serde::Serialize;
use serde_json::{json, Value};

use wb_switch_core::modules::config;
use wb_switch_core::modules::variant::WbVariant;
use wb_switch_core::modules::vscode_session::{self, CODEBUDDY_IDE_STORE, VSCODE_STORE};
use wb_switch_core::modules::{
    auth_file, codebuddy_cli, codebuddy_ide, process, vscode_cn_inject,
};

use crate::logging;
use crate::model::{mask_uid, uid_hash, Target};
use crate::switch::{client, jetbrains, vscode};

/// 客户端本地登录账号的指纹（明文 uid 只在内存里参与哈希，绝不外传）。
///
/// `uidHash = sha256("{variant}:{uid}")` 的小写 hex，与主服务 `accounts.uid_hash`
/// 同一算法；前端用它把客户端里的「当前登录账号」匹配到账号卡。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AccountTag {
    /// `cn` / `ai`。
    pub variant: &'static str,
    pub uid_hash: String,
}

impl AccountTag {
    /// uid 为空/过长时不产出（避免把脏数据哈希成「看起来有效」的指纹）。
    fn new(variant: &'static str, uid: &str) -> Option<Self> {
        let uid = uid.trim();
        if uid.is_empty() || uid.len() > 256 {
            return None;
        }
        Some(Self {
            variant,
            uid_hash: uid_hash(variant, uid),
        })
    }
}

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
    /// 客户端本地已登录账号的指纹列表。
    ///
    /// 只在启用 `OFA_SIDECAR_TOKEN` 鉴权后填充；未启用时恒为空数组（否则任何本机进程
    /// 都能拿到「账号 → 客户端」的映射）。
    pub accounts: Vec<AccountTag>,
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
            accounts: Vec::new(),
            version: None,
            supported: target.implemented(),
            detail: json!({}),
        }
    }

    pub(crate) fn unavailable(target: &'static str, reason: &str) -> Self {
        Self {
            target,
            installed: false,
            running: false,
            running_known: false,
            account_id: None,
            accounts: Vec::new(),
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
///
/// `include_accounts` 由 HTTP 层按「是否已启用 sidecar 鉴权」传入：未鉴权时
/// 连本地 uid 都不读，避免把账号映射暴露给任意本机进程。
pub trait ClientsProbe: Send + Sync {
    fn probe(&self, include_accounts: bool) -> ClientsReport;

    /// 单个客户端探测；默认走真实分派（测试可覆盖，避免触发真实进程探测）。
    fn probe_one(&self, target: &str, include_accounts: bool) -> Option<ClientInfo> {
        probe_one(target, include_accounts)
    }
}

/// 真实探测器。
#[derive(Debug, Default, Clone, Copy)]
pub struct DefaultProbe;

impl ClientsProbe for DefaultProbe {
    fn probe(&self, include_accounts: bool) -> ClientsReport {
        probe_all(include_accounts)
    }
}

/// 全部客户端（`/clients` 的固定顺序）。
const ALL_CLIENTS: [Target; 5] = [
    Target::Workbuddy,
    Target::Ide,
    Target::Cli,
    Target::Vscode,
    Target::Jetbrains,
];

/// 单个目标的探测分派：`probe_all` 与 [`probe_one`] 共用同一份映射，避免两处走偏。
fn probe_target(target: Target, include_accounts: bool) -> ClientInfo {
    match target {
        Target::Workbuddy => probe_workbuddy(include_accounts),
        Target::Ide => probe_ide(include_accounts),
        Target::Cli => probe_cli(include_accounts),
        Target::Vscode => probe_vscode(include_accounts),
        Target::Jetbrains => probe_jetbrains(include_accounts),
        Target::All => ClientInfo::unavailable("all", "all 不是单个客户端"),
    }
}

/// 并行探测全部目标。
pub fn probe_all(include_accounts: bool) -> ClientsReport {
    let clients = std::thread::scope(|scope| {
        let handles: Vec<_> = ALL_CLIENTS
            .iter()
            .map(|target| {
                let target = *target;
                scope.spawn(move || {
                    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        probe_target(target, include_accounts)
                    })) {
                        Ok(info) => info,
                        Err(_) => {
                            logging::warn(&format!(
                                "探测 {} 时发生异常，按不可用处理",
                                target.as_str()
                            ));
                            ClientInfo::unavailable(target.as_str(), "探测过程异常")
                        }
                    }
                })
            })
            .collect();
        handles
            .into_iter()
            .zip(ALL_CLIENTS.iter())
            .map(|(handle, target)| {
                handle.join().unwrap_or_else(|_| {
                    ClientInfo::unavailable(target.as_str(), "探测线程异常")
                })
            })
            .collect::<Vec<ClientInfo>>()
    });
    ClientsReport {
        clients,
        probed_at: logging::now_iso(),
    }
}

/// 单个客户端探测（`GET /clients/{target}`），返回与 [`probe_all`] 中对应条目同形的结果。
///
/// - 未知 target（含 `all`）返回 `None`；
/// - 探测过程 panic 时降级为 [`ClientInfo::unavailable`]，不把异常抛给调用方；
/// - 每个请求只探一端，不做任何缓存/节流（避免引入跨请求状态）。
pub fn probe_one(target: &str, include_accounts: bool) -> Option<ClientInfo> {
    probe_one_with(target, include_accounts, probe_target)
}

/// 可注入「实际探测函数」的版本（测试用它验证 panic 降级）。
fn probe_one_with(
    target: &str,
    include_accounts: bool,
    probe: fn(Target, bool) -> ClientInfo,
) -> Option<ClientInfo> {
    let parsed = Target::parse(target)?;
    if parsed == Target::All {
        return None;
    }
    let name = parsed.as_str();
    Some(
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            probe(parsed, include_accounts)
        }))
        .unwrap_or_else(|_| {
            logging::warn(&format!("探测 {name} 时发生异常，按不可用处理"));
            ClientInfo::unavailable(name, "探测过程异常")
        }),
    )
}

// ---------------------------------------------------------------------------
// WorkBuddy
// ---------------------------------------------------------------------------

fn probe_workbuddy(include_accounts: bool) -> ClientInfo {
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
        if include_accounts && logged_in {
            if let Some(tag) = AccountTag::new(variant.as_str(), uid) {
                info.accounts.push(tag);
            }
        }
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

fn probe_ide(include_accounts: bool) -> ClientInfo {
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
    if include_accounts {
        if let Some(variant) = ide_variant() {
            if let Some(uid) = history_uid(CODEBUDDY_IDE_STORE) {
                if let Some(tag) = AccountTag::new(variant, &uid) {
                    info.accounts.push(tag);
                }
            }
        }
    }
    info.with_detail(json!({
        "flavors": flavors,
        "note": "国内版账号写 CodeBuddy CN，国际版账号写 CodeBuddy",
    }))
}

// ---------------------------------------------------------------------------
// CodeBuddy CLI
// ---------------------------------------------------------------------------

fn probe_cli(include_accounts: bool) -> ClientInfo {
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
    if include_accounts {
        if let Some(tag) = env
            .and_then(|env| env.get("CODEBUDDY_AUTH_TOKEN"))
            .and_then(Value::as_str)
            .and_then(cli_account_from_token)
        {
            info.accounts.push(tag);
        }
    }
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

fn probe_vscode(include_accounts: bool) -> ClientInfo {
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
    if include_accounts && logged_in {
        if let Some(variant) = plugin_variant() {
            if let Some(uid) = history_uid(VSCODE_STORE) {
                if let Some(tag) = AccountTag::new(variant, &uid) {
                    info.accounts.push(tag);
                }
            }
        }
    }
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

fn probe_jetbrains(_include_accounts: bool) -> ClientInfo {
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
// 「当前登录账号」判定（只在启用鉴权后调用）
// ---------------------------------------------------------------------------

/// 会话树（`<数据根>/<uid>/<client_dir>/<uid>/history`）里最近活动过的 uid。
///
/// 只做目录枚举与 `mtime` 比较，不读任何文件内容、不解密 secret。
fn history_uid(spec: vscode_session::SessionStoreSpec) -> Option<String> {
    let root = vscode_session::store_data_root(spec)?;
    latest_history_uid(&root, spec.client_dir)
}

fn latest_history_uid(root: &Path, client_dir: &str) -> Option<String> {
    let mut best: Option<(SystemTime, String)> = None;
    let entries = std::fs::read_dir(root).ok()?;
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !is_safe_uid_dir(&name) {
            continue;
        }
        if !entry.file_type().map(|kind| kind.is_dir()).unwrap_or(false) {
            continue;
        }
        let history = entry.path().join(client_dir).join(&name).join("history");
        if !is_history_dir(&history) {
            continue;
        }
        let Some(modified) = newest_mtime(&history) else {
            continue;
        };
        // 同 mtime（粗粒度文件系统）时按名字定序，保证结果稳定。
        let better = match &best {
            None => true,
            Some((current, current_name)) => {
                modified > *current || (modified == *current && name < *current_name)
            }
        };
        if better {
            best = Some((modified, name));
        }
    }
    best.map(|(_, name)| name)
}

/// uid 目录名：只接受会话树里常见的 `[A-Za-z0-9_-]{1,128}`，并排除兜底目录。
fn is_safe_uid_dir(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 128
        && name != "."
        && name != ".."
        && name != "default"
        && name != "Public"
        && name
            .chars()
            .all(|character| character.is_ascii_alphanumeric() || character == '-' || character == '_')
}

/// 必须是真实目录（不跟随符号链接/junction），避免把根外目录的 mtime 算进来。
fn is_history_dir(path: &Path) -> bool {
    std::fs::symlink_metadata(path)
        .map(|metadata| metadata.is_dir() && !metadata.file_type().is_symlink())
        .unwrap_or(false)
}

/// 目录树（深度 ≤ 3）里最新的 `mtime`：`history/<工作区>/<会话>/{index.json,messages/*}`。
fn newest_mtime(root: &Path) -> Option<SystemTime> {
    let mut newest = std::fs::metadata(root).and_then(|meta| meta.modified()).ok();
    let mut stack = vec![(root.to_path_buf(), 0usize)];
    while let Some((dir, depth)) = stack.pop() {
        if depth >= 3 {
            continue;
        }
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            if let Ok(modified) = entry.metadata().and_then(|meta| meta.modified()) {
                if newest.map_or(true, |current| modified > current) {
                    newest = Some(modified);
                }
            }
            let is_dir = entry
                .file_type()
                .map(|kind| kind.is_dir() && !kind.is_symlink())
                .unwrap_or(false);
            if is_dir {
                stack.push((entry.path(), depth + 1));
            }
        }
    }
    newest
}

/// IDE 档位判定（两个 IDE 共用一棵会话树，只能从「谁更确定在用」推）。
///
/// 优先级：唯一已登录的档位 → 唯一运行中的档位 → 唯一安装的档位；都不唯一就返回
/// `None`（宁可不标，也不猜错档位把指纹算到别的账号上）。
fn ide_variant() -> Option<&'static str> {
    use vscode_cn_inject::CodeBuddyIdeFlavor as Flavor;
    let flavors = [Flavor::Cn, Flavor::Intl];
    let mut logged_in = [false; 2];
    let mut running = [false; 2];
    let mut installed = [false; 2];
    for (index, flavor) in flavors.iter().enumerate() {
        logged_in[index] = vscode_cn_inject::has_secret_row_for(flavor.target(), None).unwrap_or(false);
        running[index] = match flavor {
            Flavor::Cn => wb_switch_core::modules::codebuddy_cn_ide::is_codebuddy_cn_running(),
            Flavor::Intl => codebuddy_ide::is_codebuddy_ide_running(),
        };
        installed[index] = vscode_cn_inject::codebuddy_ide_data_dir(*flavor)
            .is_some_and(|dir| dir.is_dir());
    }
    ide_variant_from(logged_in, running, installed)
}

fn ide_variant_from(
    logged_in: [bool; 2],
    running: [bool; 2],
    installed: [bool; 2],
) -> Option<&'static str> {
    fn only_one(flags: [bool; 2]) -> Option<usize> {
        match flags {
            [true, false] => Some(0),
            [false, true] => Some(1),
            _ => None,
        }
    }
    let index = only_one(logged_in)
        .or_else(|| only_one(running))
        .or_else(|| only_one(installed))?;
    Some(if index == 0 { "cn" } else { "ai" })
}

/// VS Code 插件挂在哪个站点。
///
/// 插件对 CN / 国际版共用同一个 extension id 与 secret key，档位只在加密载荷里；
/// 因此不解密，只读它在 `state.vscdb` 里缓存的**非密**状态（市场链接、endpoint 等）
/// 里出现过的站点域名。两个域名都在或都不在都算「无法判定」。
fn plugin_variant() -> Option<&'static str> {
    let marker = plugin_site_marker()?;
    vscode_variant_from(&marker)
}

fn vscode_variant_from(marker: &str) -> Option<&'static str> {
    let lower = marker.to_ascii_lowercase();
    match (lower.contains("workbuddy.ai"), lower.contains("codebuddy.cn")) {
        (true, false) => Some("ai"),
        (false, true) => Some("cn"),
        _ => None,
    }
}

/// 插件缓存的非密状态（`Tencent-Cloud.coding-copilot` 这一项），只读打开。
fn plugin_site_marker() -> Option<String> {
    let path = vscode_cn_inject::state_db_path_for(&vscode::VSCODE_TARGET)?;
    if !path.is_file() {
        return None;
    }
    let conn = rusqlite::Connection::open_with_flags(
        &path,
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .ok()?;
    let mut statement = conn
        .prepare("SELECT value FROM ItemTable WHERE key = ?1")
        .ok()?;
    let value: rusqlite::types::Value = statement
        .query_row(["Tencent-Cloud.coding-copilot"], |row| row.get(0))
        .ok()?;
    match value {
        rusqlite::types::Value::Text(text) => Some(text),
        rusqlite::types::Value::Blob(bytes) => Some(String::from_utf8_lossy(&bytes).into_owned()),
        _ => None,
    }
}

/// CLI 登录态（JWT）里的账号：`sub` 是 uid，`iss` 表达档位。
///
/// 不验签（只做本地映射，token 真伪由客户端自己负责），不打印 token/payload。
fn cli_account_from_token(token: &str) -> Option<AccountTag> {
    let token = crate::model::strip_bearer(token);
    let payload = decode_jwt_payload(token)?;
    let uid = payload.get("sub").and_then(Value::as_str)?;
    let issuer = payload.get("iss").and_then(Value::as_str)?.to_ascii_lowercase();
    let variant = if issuer.contains("codebuddy.cn") {
        "cn"
    } else if issuer.contains("workbuddy.ai") {
        "ai"
    } else {
        return None;
    };
    AccountTag::new(variant, uid)
}

/// 解 JWT 第二段（base64url，可带/不带 padding）。失败一律 `None`。
fn decode_jwt_payload(token: &str) -> Option<Value> {
    let mut segments = token.split('.');
    let _header = segments.next()?;
    let payload = segments.next()?;
    if payload.is_empty() || payload.len() > 64 * 1024 {
        return None;
    }
    use base64::Engine;
    let bytes = base64::engine::general_purpose::URL_SAFE_NO_PAD
        .decode(payload.trim_end_matches('='))
        .ok()?;
    serde_json::from_slice(&bytes).ok()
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
        let report = probe_all(false);
        let targets: Vec<&str> = report.clients.iter().map(|client| client.target).collect();
        assert_eq!(
            targets,
            vec!["workbuddy", "ide", "cli", "vscode", "jetbrains"]
        );
        assert!(!report.probed_at.is_empty());
    }

    #[test]
    fn supported_flag_follows_target_matrix() {
        let report = probe_all(false);
        for client in &report.clients {
            let target = Target::parse(client.target).expect("已知 target");
            assert_eq!(client.supported, target.implemented(), "{}", client.target);
        }
    }

    #[test]
    fn running_known_is_true_for_every_target_on_windows() {
        let report = probe_all(false);
        for client in &report.clients {
            assert_eq!(client.running_known, cfg!(windows), "{}", client.target);
        }
    }

    #[test]
    fn serialized_report_uses_camel_case_and_never_leaks_tokens() {
        let report = probe_all(false);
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

    // -----------------------------------------------------------------------
    // 当前账号指纹
    // -----------------------------------------------------------------------

    /// `WB_SWITCH_HOME` 是进程级环境变量：涉及它的用例串行执行。
    static HOME_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn lock_home() -> std::sync::MutexGuard<'static, ()> {
        HOME_LOCK.lock().unwrap_or_else(|error| error.into_inner())
    }

    fn temp_root(tag: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "ofa-sidecar-probe-{tag}-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    /// 进程级家目录沙箱：`WB_SWITCH_HOME` 同时覆盖 auth 文件与 CLI settings。
    struct HomeSandbox {
        dir: PathBuf,
        previous: Option<std::ffi::OsString>,
    }

    impl HomeSandbox {
        fn new(tag: &str) -> Self {
            let dir = temp_root(tag);
            let previous = std::env::var_os("WB_SWITCH_HOME");
            std::env::set_var("WB_SWITCH_HOME", &dir);
            Self { dir, previous }
        }

        fn write_auth(&self, variant: WbVariant, value: Value) {
            let path = auth_file::auth_file_path(variant);
            std::fs::create_dir_all(path.parent().expect("auth 目录")).unwrap();
            std::fs::write(&path, serde_json::to_string_pretty(&value).unwrap()).unwrap();
        }

        fn write_settings(&self, value: Value) {
            let path = self.dir.join(".codebuddy").join("settings.json");
            std::fs::create_dir_all(path.parent().expect("settings 目录")).unwrap();
            std::fs::write(&path, serde_json::to_string_pretty(&value).unwrap()).unwrap();
        }
    }

    impl Drop for HomeSandbox {
        fn drop(&mut self) {
            match self.previous.take() {
                Some(value) => std::env::set_var("WB_SWITCH_HOME", value),
                None => std::env::remove_var("WB_SWITCH_HOME"),
            }
            let _ = std::fs::remove_dir_all(&self.dir);
        }
    }

    /// 手工拼 JWT：header.payload.signature（payload 段是 base64url 无 padding）。
    fn jwt(claims: Value) -> String {
        use base64::Engine;
        let encode = |bytes: &[u8]| base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes);
        format!(
            "{}.{}.{}",
            encode(br#"{"alg":"none","typ":"JWT"}"#),
            encode(claims.to_string().as_bytes()),
            encode(b"signature")
        )
    }

    #[test]
    fn probe_one_rejects_unknown_and_aggregate_targets() {
        for target in ["nope", "all", "", "  ", "workbuddy_"] {
            assert!(probe_one(target, false).is_none(), "{target}");
        }
    }

    #[test]
    fn probe_one_dispatches_every_client() {
        for name in ["workbuddy", "ide", "cli", "vscode", "jetbrains"] {
            let info = probe_one(name, false).unwrap_or_else(|| panic!("{name} 应可探测"));
            assert_eq!(info.target, name, "分派到了错误的探测函数");
            assert!(info.accounts.is_empty(), "关闭 gating 时不得收集账号");
        }
        // 别名归一化：返回的 target 始终是规范名。
        assert_eq!(
            probe_one("desktop", false).map(|info| info.target),
            Some("workbuddy")
        );
    }

    #[test]
    fn probe_one_degrades_to_unavailable_on_panic() {
        fn exploding(_target: Target, _include_accounts: bool) -> ClientInfo {
            panic!("模拟探测实现 panic");
        }
        let info = probe_one_with("ide", false, exploding).expect("已识别的 target 应返回结果");
        assert_eq!(info.target, "ide");
        assert!(!info.running_known);
        assert!(!info.supported);
        assert!(info.detail.get("error").and_then(Value::as_str).is_some());
    }

    #[test]
    fn cli_account_reads_uid_and_variant_from_jwt() {
        let cn = jwt(json!({"sub": "uid-cli-cn", "iss": "https://www.codebuddy.cn"}));
        let tag = cli_account_from_token(&cn).expect("国内版 JWT 应能解析");
        assert_eq!(tag.variant, "cn");
        assert_eq!(tag.uid_hash, uid_hash("cn", "uid-cli-cn"));

        let ai = jwt(json!({"sub": "uid-cli-ai", "iss": "https://api.workbuddy.ai/oauth"}));
        let tag = cli_account_from_token(&ai).expect("国际版 JWT 应能解析");
        assert_eq!(tag.variant, "ai");
        assert_eq!(tag.uid_hash, uid_hash("ai", "uid-cli-ai"));
    }

    #[test]
    fn cli_account_accepts_bearer_prefix_and_padded_payload() {
        use base64::Engine;
        let payload = base64::engine::general_purpose::URL_SAFE.encode(
            json!({"sub": "uid-pad", "iss": "https://www.codebuddy.cn"})
                .to_string()
                .as_bytes(),
        );
        assert!(payload.ends_with('='), "本用例需要带 padding 的 payload");
        let token = format!("header.{payload}.signature");
        let tag = cli_account_from_token(&format!("Bearer {token}")).expect("应容忍前缀与 padding");
        assert_eq!(tag.uid_hash, uid_hash("cn", "uid-pad"));
    }

    #[test]
    fn cli_account_rejects_broken_or_incomplete_tokens() {
        for token in ["", "not-a-jwt", "only.two", "a.!!!.c", "a..c"] {
            assert!(cli_account_from_token(token).is_none(), "{token}");
        }
        // 合法 base64 但 payload 不是 JSON。
        use base64::Engine;
        let not_json = format!(
            "header.{}.signature",
            base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(b"plain text")
        );
        assert!(cli_account_from_token(&not_json).is_none());

        // 缺 sub / 缺 iss / iss 不认识 / sub 为空。
        for claims in [
            json!({"iss": "https://www.codebuddy.cn"}),
            json!({"sub": "uid-x"}),
            json!({"sub": "uid-x", "iss": "https://example.com"}),
            json!({"sub": "", "iss": "https://www.codebuddy.cn"}),
            json!({"sub": 42, "iss": "https://www.codebuddy.cn"}),
        ] {
            assert!(
                cli_account_from_token(&jwt(claims.clone())).is_none(),
                "{claims}"
            );
        }
    }

    #[test]
    fn vscode_variant_detects_a_single_cached_site() {
        assert_eq!(
            vscode_variant_from(r#"{"url":"https://download.codebuddy.cn/market"}"#),
            Some("cn")
        );
        assert_eq!(
            vscode_variant_from(r#"{"endpoint":"https://api.workbuddy.ai"}"#),
            Some("ai")
        );
        assert_eq!(vscode_variant_from("no domain here"), None);
        assert_eq!(vscode_variant_from(""), None);
        // 两个站点都出现 = 无法判定，宁可空。
        assert_eq!(
            vscode_variant_from("https://www.codebuddy.cn https://api.workbuddy.ai"),
            None
        );
    }

    #[test]
    fn ide_variant_prefers_the_only_logged_in_flavor() {
        assert_eq!(
            ide_variant_from([true, false], [true, true], [true, true]),
            Some("cn")
        );
        assert_eq!(
            ide_variant_from([false, true], [false, false], [true, false]),
            Some("ai")
        );
    }

    #[test]
    fn ide_variant_falls_back_to_running_then_installed() {
        assert_eq!(
            ide_variant_from([false, false], [false, true], [true, true]),
            Some("ai")
        );
        assert_eq!(
            ide_variant_from([false, false], [false, false], [true, false]),
            Some("cn")
        );
        assert_eq!(
            ide_variant_from([false, false], [false, false], [false, false]),
            None
        );
    }

    #[test]
    fn ide_variant_stays_empty_when_both_flavors_are_plausible() {
        assert_eq!(
            ide_variant_from([true, true], [true, true], [true, true]),
            None
        );
        assert_eq!(
            ide_variant_from([false, false], [true, true], [true, true]),
            None
        );
        assert_eq!(
            ide_variant_from([false, false], [false, false], [true, true]),
            None
        );
    }

    /// 在 `<root>/<uid>/<client_dir>/<uid>/history/<ws>/<session>/index.json` 上打 mtime。
    fn seed_history(root: &Path, client_dir: &str, uid: &str, modified_secs: u64) {
        let dir = root
            .join(uid)
            .join(client_dir)
            .join(uid)
            .join("history")
            .join("ws")
            .join("session");
        std::fs::create_dir_all(&dir).unwrap();
        let file = std::fs::File::create(dir.join("index.json")).unwrap();
        file.set_times(
            std::fs::FileTimes::new().set_modified(
                std::time::UNIX_EPOCH + std::time::Duration::from_secs(modified_secs),
            ),
        )
        .unwrap();
    }

    #[test]
    fn latest_history_uid_keeps_the_most_recent_account() {
        let root = temp_root("history-newest");
        seed_history(&root, "VSCode", "uid-old", 1_700_000_000);
        seed_history(&root, "VSCode", "uid-new", 1_700_000_900);
        assert_eq!(
            latest_history_uid(&root, "VSCode").as_deref(),
            Some("uid-new")
        );
        // 只认对应客户端段：IDE 段不存在时不算。
        assert_eq!(latest_history_uid(&root, "CodeBuddyIDE"), None);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn latest_history_uid_skips_bootstrap_and_unsafe_names() {
        let root = temp_root("history-unsafe");
        seed_history(&root, "VSCode", "default", 1_800_000_000);
        seed_history(&root, "VSCode", "Public", 1_800_000_100);
        seed_history(&root, "VSCode", "uid-real", 1_700_000_000);
        assert_eq!(
            latest_history_uid(&root, "VSCode").as_deref(),
            Some("uid-real")
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn latest_history_uid_ignores_account_dirs_without_history() {
        let root = temp_root("history-missing");
        std::fs::create_dir_all(root.join("uid-empty").join("VSCode").join("uid-empty")).unwrap();
        assert_eq!(latest_history_uid(&root, "VSCode"), None);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn workbuddy_accounts_cover_every_logged_in_variant() {
        let _guard = lock_home();
        let sandbox = HomeSandbox::new("wb-accounts");
        sandbox.write_auth(
            WbVariant::Cn,
            json!({"account": {"uid": "uid-wb-cn"}, "auth": {"accessToken": "token-cn-value"}}),
        );
        sandbox.write_auth(
            WbVariant::Ai,
            json!({"account": {"uid": "uid-wb-ai"}, "auth": {"accessToken": "token-ai-value"}}),
        );

        let info = probe_workbuddy(true);
        assert_eq!(info.accounts.len(), 2);
        assert_eq!(info.accounts[0].variant, "cn");
        assert_eq!(info.accounts[0].uid_hash, uid_hash("cn", "uid-wb-cn"));
        assert_eq!(info.accounts[1].variant, "ai");
        assert_eq!(info.accounts[1].uid_hash, uid_hash("ai", "uid-wb-ai"));

        let text = serde_json::to_string(&info).unwrap();
        assert!(text.contains("\"uidHash\""));
        assert!(!text.contains("uid-wb-cn"), "响应不得出现完整 uid");
        assert!(!text.contains("uid-wb-ai"), "响应不得出现完整 uid");
        assert!(!text.contains("token-cn-value"));
        assert!(!text.contains("token-ai-value"));
    }

    #[test]
    fn workbuddy_accounts_stay_empty_when_gating_is_off() {
        let _guard = lock_home();
        let sandbox = HomeSandbox::new("wb-gated");
        sandbox.write_auth(
            WbVariant::Cn,
            json!({"account": {"uid": "uid-hidden"}, "auth": {"accessToken": "token-hidden"}}),
        );
        let info = probe_workbuddy(false);
        assert!(info.accounts.is_empty());
        assert!(!serde_json::to_string(&info).unwrap().contains("uid-hidden"));
    }

    #[test]
    fn workbuddy_logged_out_or_uidless_files_produce_no_accounts() {
        let _guard = lock_home();
        let sandbox = HomeSandbox::new("wb-logged-out");
        // 有 token 没 uid。
        sandbox.write_auth(
            WbVariant::Cn,
            json!({"account": {}, "auth": {"accessToken": "token-only"}}),
        );
        // 有 uid 没 token（视为未登录）。
        sandbox.write_auth(WbVariant::Ai, json!({"account": {"uid": "uid-no-token"}}));
        assert!(probe_workbuddy(true).accounts.is_empty());
    }

    #[test]
    fn cli_account_is_read_from_the_settings_jwt() {
        let _guard = lock_home();
        let sandbox = HomeSandbox::new("cli-accounts");
        let token = jwt(json!({"sub": "uid-cli", "iss": "https://www.codebuddy.cn"}));
        sandbox.write_settings(json!({"env": {"CODEBUDDY_AUTH_TOKEN": token}}));

        let info = probe_cli(true);
        assert_eq!(info.accounts.len(), 1);
        assert_eq!(info.accounts[0].variant, "cn");
        assert_eq!(info.accounts[0].uid_hash, uid_hash("cn", "uid-cli"));
        let text = serde_json::to_string(&info).unwrap();
        assert!(!text.contains("uid-cli"), "响应不得出现完整 uid");
        assert!(!text.contains(&token), "响应不得出现原始 JWT");
    }

    #[test]
    fn cli_broken_or_foreign_tokens_produce_no_accounts() {
        let _guard = lock_home();
        let sandbox = HomeSandbox::new("cli-broken");
        for token in [
            "garbage".to_string(),
            jwt(json!({"sub": "uid-x", "iss": "https://example.com"})),
        ] {
            sandbox.write_settings(json!({"env": {"CODEBUDDY_AUTH_TOKEN": token}}));
            assert!(probe_cli(true).accounts.is_empty(), "{token}");
        }
        // 未登录（无 token）也是空。
        sandbox.write_settings(json!({"env": {}}));
        assert!(probe_cli(true).accounts.is_empty());
    }
}
