//! 退出客户端本机登录态（只清该应用的本地凭据，不删 OFA 账号）。
//!
//! 语义：
//! - **只动本机客户端的登录态**：WorkBuddy 登录文件、IDE / VS Code 的 Safe Storage
//!   secret 行、CLI 的 settings env、JetBrains 的 `secret-storage.xml`；
//! - **不读 token 明文**：SQLite 只按 key 删除、XML 只按 key 过滤，CLI 必须读整个
//!   settings 才能保留其它键，但绝不打印；
//! - **幂等**：本来没登录也返回 `cleared: true`，只是 message 说「本就未登录」；
//! - **运行中拒绝**：客户端在跑时写盘会被覆盖（或在退出时回写旧凭据），所以要求先退出应用
//!   （`409 client_running`，message 含「请先退出应用」）；
//! - **不碰 `~/.wb-switch`**：不读写账号库、不写备份目录。
//!
//! 与切号不同的是：这里不需要账号载荷，也不重启客户端（客户端本来就必须是关闭状态）。

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::Deserialize;
use serde_json::{json, Value};

use wb_switch_core::modules::config::atomic_write;
use wb_switch_core::modules::variant::WbVariant;
use wb_switch_core::modules::vscode_cn_inject::{
    self, CodeBuddyIdeFlavor, VscodeSafeStorageTarget,
};
use wb_switch_core::modules::{auth_file, codebuddy_cn_ide, codebuddy_ide, vscode_ext};

use crate::model::Target;
use crate::switch::{client, jetbrains, vscode, RunError};

/// `~/.codebuddy/settings.json` 里的 CLI 认证键（与切号同一常量口径）。
const CLI_AUTH_TOKEN: &str = "CODEBUDDY_AUTH_TOKEN";
/// SQLite 被占用时的重试次数（总计 3 次尝试）。
const SQLITE_ATTEMPTS: usize = 3;
const SQLITE_RETRY_DELAY: Duration = Duration::from_millis(120);

/// `POST /logout` 请求体。
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LogoutRequest {
    pub target: String,
    /// `workbuddy` / `ide` 必填；其余目标忽略（也接受 `cn` / `ai` 以便统一调用）。
    #[serde(default)]
    pub variant: Option<String>,
}

/// 各客户端的运行态（测试注入；生产由 [`Deps::production`] 计算）。
#[derive(Debug, Clone, Copy, Default)]
pub struct Running {
    pub workbuddy_cn: bool,
    pub workbuddy_ai: bool,
    pub ide_cn: bool,
    pub ide_intl: bool,
    pub vscode: bool,
    pub jetbrains: bool,
}

/// 可注入的路径与运行态（生产用 [`Deps::production`]；测试覆盖到临时目录并固定运行态）。
pub struct Deps {
    pub running: Running,
    /// 覆盖 WorkBuddy 登录文件路径（测试）。
    pub workbuddy_auth: Option<PathBuf>,
    /// 覆盖 IDE 的 `state.vscdb`（测试）。
    pub ide_db: Option<PathBuf>,
    /// 覆盖 VS Code 的 `state.vscdb`（测试）。
    pub vscode_db: Option<PathBuf>,
    /// 覆盖 CLI 的 `settings.json`（测试）。
    pub cli_settings: Option<PathBuf>,
    /// 覆盖 JetBrains 配置根（测试）。
    pub jetbrains_root: Option<PathBuf>,
}

impl Deps {
    /// 生产依赖：真实路径 + 真实进程探测。
    pub fn production() -> Self {
        Self {
            running: Running {
                workbuddy_cn: wb_switch_core::modules::process::is_workbuddy_running(WbVariant::Cn),
                workbuddy_ai: wb_switch_core::modules::process::is_workbuddy_running(WbVariant::Ai),
                ide_cn: codebuddy_cn_ide::is_codebuddy_cn_running(),
                ide_intl: codebuddy_ide::is_codebuddy_ide_running(),
                vscode: vscode_ext::is_vscode_running(),
                jetbrains: jetbrains_running(),
            },
            workbuddy_auth: None,
            ide_db: None,
            vscode_db: None,
            cli_settings: None,
            jetbrains_root: None,
        }
    }

    fn workbuddy_auth_path(&self, variant: WbVariant) -> PathBuf {
        self.workbuddy_auth
            .clone()
            .unwrap_or_else(|| auth_file::auth_file_path(variant))
    }

    fn cli_settings_path(&self) -> PathBuf {
        self.cli_settings
            .clone()
            .unwrap_or_else(crate::switch::cli::settings_path)
    }
}

/// JetBrains 是否有「我们要清理的目标」在运行。
///
/// 与切号一致：只拦能映射到配置目录、且该目录属于已装插件的产品；映射不出来的进程
/// 无法判断归属，保守拦下（写盘可能被它退出时覆盖）。
fn jetbrains_running() -> bool {
    let Some(root) = jetbrains::config_root() else {
        return false;
    };
    let names: Vec<String> = jetbrains::list_targets(&root)
        .into_iter()
        .map(|target| target.name)
        .collect();
    if names.is_empty() {
        return false;
    }
    client::jetbrains_instances().iter().any(|instance| {
        instance
            .config_dir
            .as_deref()
            .map(|name| names.iter().any(|target| target == name))
            .unwrap_or(true)
    })
}

/// 可注入的退出执行器（生产用 [`RealLogoutRunner`]；测试注入固定结果验证 HTTP 映射）。
pub trait LogoutRunner: Send + Sync {
    fn name(&self) -> &'static str;
    fn run(&self, request: LogoutRequest) -> Result<Value, RunError>;
}

/// 真实执行器。
#[derive(Debug, Default, Clone, Copy)]
pub struct RealLogoutRunner;

impl LogoutRunner for RealLogoutRunner {
    fn name(&self) -> &'static str {
        "core"
    }

    fn run(&self, request: LogoutRequest) -> Result<Value, RunError> {
        run(request)
    }
}

/// 生产入口。
///
/// 先做纯参数校验，再算 [`Deps::production`]（进程探测要走 `tasklist`，不该为一次
/// 非法请求付这个代价）。
pub fn run(request: LogoutRequest) -> Result<Value, RunError> {
    let (target, variant) = parse_request(&request)?;
    run_plan(target, variant, &Deps::production())
}

/// 可注入依赖的入口。
pub fn run_with(request: LogoutRequest, deps: &Deps) -> Result<Value, RunError> {
    let (target, variant) = parse_request(&request)?;
    run_plan(target, variant, deps)
}

fn parse_request(request: &LogoutRequest) -> Result<(Target, Option<WbVariant>), RunError> {
    let Some(target) = Target::parse(&request.target) else {
        return Err(RunError::invalid_request(format!(
            "未知 target: {}（支持 workbuddy/ide/cli/vscode/jetbrains）",
            request.target
        )));
    };
    if target == Target::All {
        return Err(RunError::invalid_request(
            "target=all 不支持退出登录：请对具体客户端逐个调用",
        ));
    }
    let variant = match request
        .variant
        .as_deref()
        .map(str::trim)
        .filter(|raw| !raw.is_empty())
    {
        Some(raw) => Some(parse_variant(raw).ok_or_else(|| {
            RunError::invalid_request(format!("variant 只能是 cn 或 ai（收到 {raw}）"))
        })?),
        None => None,
    };
    Ok((target, variant))
}

fn run_plan(
    target: Target,
    variant: Option<WbVariant>,
    deps: &Deps,
) -> Result<Value, RunError> {
    match target {
        Target::Workbuddy => logout_workbuddy(require_variant(target, variant)?, deps),
        Target::Ide => logout_ide(require_variant(target, variant)?, deps),
        Target::Cli => logout_cli(deps),
        Target::Vscode => logout_vscode(deps),
        Target::Jetbrains => logout_jetbrains(deps),
        Target::All => unreachable!("parse_request 已拒绝"),
    }
}

/// 严格解析档位：`WbVariant::parse` 对未知值会回落国内版，这里不能接受这种歧义。
fn parse_variant(raw: &str) -> Option<WbVariant> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "cn" => Some(WbVariant::Cn),
        "ai" => Some(WbVariant::Ai),
        _ => None,
    }
}

fn require_variant(target: Target, variant: Option<WbVariant>) -> Result<WbVariant, RunError> {
    variant.ok_or_else(|| {
        RunError::invalid_request(format!(
            "target={} 需要 variant（cn 或 ai）：同一客户端可能同时登录两档",
            target.as_str()
        ))
    })
}

fn outcome(target: Target, variant: Option<WbVariant>, cleared: bool, label: &str) -> Value {
    let message = if cleared {
        format!("已退出 {label} 登录")
    } else {
        format!("{label} 本就未登录")
    };
    json!({
        "ok": true,
        "target": target.as_str(),
        "variant": variant.map(WbVariant::as_str),
        "cleared": true,
        "message": message,
    })
}

// ---------------------------------------------------------------------------
// WorkBuddy：删对应档位的登录文件
// ---------------------------------------------------------------------------

fn logout_workbuddy(variant: WbVariant, deps: &Deps) -> Result<Value, RunError> {
    let running = match variant {
        WbVariant::Cn => deps.running.workbuddy_cn,
        WbVariant::Ai => deps.running.workbuddy_ai,
    };
    if running {
        return Err(RunError::client_running(
            "WorkBuddy 正在运行，请先退出应用后再退出登录",
        ));
    }
    let path = deps.workbuddy_auth_path(variant);
    let cleared = match std::fs::remove_file(&path) {
        Ok(()) => true,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        Err(error) => {
            return Err(RunError::logout_failed(format!(
                "删除 WorkBuddy 登录文件失败：{error}"
            ))
            .with_details(json!({ "stage": "remove_auth_file" })));
        }
    };
    Ok(outcome(Target::Workbuddy, Some(variant), cleared, "WorkBuddy"))
}

// ---------------------------------------------------------------------------
// IDE / VS Code：删 state.vscdb 里的 secret 行
// ---------------------------------------------------------------------------

fn logout_ide(variant: WbVariant, deps: &Deps) -> Result<Value, RunError> {
    let (flavor, running) = match variant {
        WbVariant::Cn => (CodeBuddyIdeFlavor::Cn, deps.running.ide_cn),
        WbVariant::Ai => (CodeBuddyIdeFlavor::Intl, deps.running.ide_intl),
    };
    if running {
        return Err(RunError::client_running(
            "CodeBuddy IDE 正在运行，请先退出应用后再退出登录",
        ));
    }
    let db = deps
        .ide_db
        .clone()
        .or_else(|| vscode_cn_inject::state_db_path_for(flavor.target()));
    let cleared = match db {
        Some(path) => delete_secret_row(&path, flavor.target())?,
        None => false,
    };
    Ok(outcome(Target::Ide, Some(variant), cleared, "CodeBuddy IDE"))
}

fn logout_vscode(deps: &Deps) -> Result<Value, RunError> {
    if deps.running.vscode {
        return Err(RunError::client_running(
            "VS Code 正在运行，请先退出应用后再退出登录",
        ));
    }
    let db = deps
        .vscode_db
        .clone()
        .or_else(|| vscode_cn_inject::state_db_path_for(&vscode::VSCODE_TARGET));
    let cleared = match db {
        Some(path) => delete_secret_row(&path, &vscode::VSCODE_TARGET)?,
        None => false,
    };
    Ok(outcome(Target::Vscode, None, cleared, "VS Code CodeBuddy 插件"))
}

/// 删除 Safe Storage secret 行；DB / 表 / 行不存在都算「本就没登录」。
///
/// 只在 SQLite 忙或文件被短暂占用时重试（最多 3 次尝试），失败统一 `logout_failed`。
fn delete_secret_row(db: &Path, target: &VscodeSafeStorageTarget) -> Result<bool, RunError> {
    if !db.is_file() {
        return Ok(false);
    }
    let item_key = vscode_cn_inject::secret_storage_item_key_for(target);
    let mut last_error = String::new();
    for attempt in 0..SQLITE_ATTEMPTS {
        match try_delete_secret_row(db, &item_key) {
            Ok(cleared) => return Ok(cleared),
            Err(error) if error.to_ascii_lowercase().contains("no such table") => {
                // 空库 / 客户端从未初始化 ItemTable：没有登录态可清。
                return Ok(false);
            }
            Err(error) => {
                last_error = error;
                if attempt + 1 < SQLITE_ATTEMPTS {
                    std::thread::sleep(SQLITE_RETRY_DELAY);
                }
            }
        }
    }
    Err(RunError::logout_failed(format!(
        "清理客户端登录态失败：{last_error}"
    )))
}

fn try_delete_secret_row(db: &Path, item_key: &str) -> Result<bool, String> {
    let conn = rusqlite::Connection::open(db).map_err(|error| error.to_string())?;
    let deleted = conn
        .execute("DELETE FROM ItemTable WHERE key = ?1", [item_key])
        .map_err(|error| error.to_string())?;
    Ok(deleted > 0)
}

// ---------------------------------------------------------------------------
// CodeBuddy CLI：删 settings.json 的 env.CODEBUDDY_AUTH_TOKEN
// ---------------------------------------------------------------------------

fn logout_cli(deps: &Deps) -> Result<Value, RunError> {
    let settings = deps.cli_settings_path();
    if !settings.is_file() {
        return Ok(outcome(Target::Cli, None, false, "CodeBuddy CLI"));
    }
    let text = std::fs::read_to_string(&settings).map_err(|error| {
        RunError::logout_failed(format!("读取 CodeBuddy CLI 配置失败：{error}"))
    })?;
    let mut value: Value = serde_json::from_str(&text).map_err(|_| {
        RunError::logout_failed("CodeBuddy CLI settings.json 不是有效 JSON，未做任何修改")
    })?;
    let Some(env) = value.get_mut("env").and_then(Value::as_object_mut) else {
        return Ok(outcome(Target::Cli, None, false, "CodeBuddy CLI"));
    };
    if env.remove(CLI_AUTH_TOKEN).is_none() {
        return Ok(outcome(Target::Cli, None, false, "CodeBuddy CLI"));
    }
    // 只删 token：region / baseUrl 等其它 env 键原样保留（下次启动仍知道站点）。
    let serialized = serde_json::to_string_pretty(&value)
        .map_err(|error| RunError::logout_failed(format!("序列化 CLI 配置失败：{error}")))?;
    atomic_write(&settings, &serialized).map_err(|error| {
        RunError::logout_failed(format!("写入 CodeBuddy CLI 配置失败：{error}"))
    })?;
    Ok(outcome(Target::Cli, None, true, "CodeBuddy CLI"))
}

// ---------------------------------------------------------------------------
// JetBrains：删每个已装插件 IDE 的 secret-storage.xml 里的会话 key
// ---------------------------------------------------------------------------

fn logout_jetbrains(deps: &Deps) -> Result<Value, RunError> {
    let root = deps
        .jetbrains_root
        .clone()
        .or_else(jetbrains::config_root);
    let targets = root
        .as_deref()
        .map(jetbrains::list_targets)
        .unwrap_or_default();
    if targets.is_empty() {
        return Ok(outcome(Target::Jetbrains, None, false, "JetBrains 插件"));
    }
    if deps.running.jetbrains {
        return Err(RunError::client_running(
            "JetBrains IDE 正在运行，请先退出应用后再退出登录",
        ));
    }

    // 先全部读出来算好新内容，再逐个原子写：读取失败时一个文件都不会动。
    struct Change {
        path: PathBuf,
        previous: String,
        next: String,
        name: String,
    }
    let mut changes: Vec<Change> = Vec::new();
    for target in &targets {
        let path = jetbrains::secret_path_for(&target.config_dir);
        if !path.is_file() {
            continue;
        }
        let previous = std::fs::read_to_string(&path).map_err(|error| {
            RunError::logout_failed(format!("读取 {} 的 login 配置失败：{error}", target.name))
        })?;
        let entries = jetbrains::parse_secret_entries(&previous);
        if !entries.iter().any(|(key, _)| key == jetbrains::SECRET_KEY) {
            continue;
        }
        let kept: Vec<(String, String)> = entries
            .into_iter()
            .filter(|(key, _)| key != jetbrains::SECRET_KEY)
            .collect();
        changes.push(Change {
            path,
            previous,
            next: jetbrains::serialize_secret_entries(&kept),
            name: target.name.clone(),
        });
    }
    if changes.is_empty() {
        return Ok(outcome(Target::Jetbrains, None, false, "JetBrains 插件"));
    }

    for index in 0..changes.len() {
        if let Err(error) = atomic_write(&changes[index].path, &changes[index].next) {
            // 回滚已经写过的（内存里的原文），避免「一半 IDE 登出、一半没登出」。
            for done in &changes[..index] {
                let _ = atomic_write(&done.path, &done.previous);
            }
            return Err(RunError::logout_failed(format!(
                "写入 {} 的 login 配置失败：{error}",
                changes[index].name
            )));
        }
    }
    Ok(outcome(Target::Jetbrains, None, true, "JetBrains 插件"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn variant_parsing_is_strict() {
        assert_eq!(parse_variant("cn"), Some(WbVariant::Cn));
        assert_eq!(parse_variant(" AI "), Some(WbVariant::Ai));
        assert_eq!(parse_variant("intl"), None);
        assert_eq!(parse_variant(""), None);
        assert_eq!(parse_variant("cnn"), None);
    }

    #[test]
    fn unknown_and_all_targets_are_rejected() {
        for target in ["nope", "all", ""] {
            let error = run_with(
                LogoutRequest {
                    target: target.to_string(),
                    variant: Some("cn".into()),
                },
                &Deps {
                    running: Running::default(),
                    workbuddy_auth: None,
                    ide_db: None,
                    vscode_db: None,
                    cli_settings: None,
                    jetbrains_root: None,
                },
            )
            .expect_err("应拒绝");
            assert_eq!(error.code, crate::error::code::INVALID_REQUEST, "{target}");
        }
    }

    #[test]
    fn workbuddy_and_ide_require_a_variant() {
        let deps = Deps {
            running: Running::default(),
            workbuddy_auth: None,
            ide_db: None,
            vscode_db: None,
            cli_settings: None,
            jetbrains_root: None,
        };
        for target in ["workbuddy", "ide"] {
            let error = run_with(
                LogoutRequest {
                    target: target.to_string(),
                    variant: None,
                },
                &deps,
            )
            .expect_err("缺 variant 应 400");
            assert_eq!(error.code, crate::error::code::INVALID_REQUEST);
            assert!(error.message.contains("variant"));
        }
    }

    #[test]
    fn invalid_variant_is_rejected_before_touching_anything() {
        let dir = std::env::temp_dir().join(format!(
            "ofa-sidecar-logout-invalid-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let auth = dir.join("workbuddy-desktop.info");
        std::fs::write(&auth, "{\"account\":{\"uid\":\"x\"}}").unwrap();
        let error = run_with(
            LogoutRequest {
                target: "workbuddy".into(),
                variant: Some("intl".into()),
            },
            &Deps {
                running: Running::default(),
                workbuddy_auth: Some(auth.clone()),
                ide_db: None,
                vscode_db: None,
                cli_settings: None,
                jetbrains_root: None,
            },
        )
        .expect_err("非法 variant");
        assert_eq!(error.code, crate::error::code::INVALID_REQUEST);
        assert!(auth.exists(), "参数错误不应删文件");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
