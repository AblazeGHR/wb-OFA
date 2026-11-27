//! JetBrains IDE（IDEA / PyCharm 系）切号：写 `options/secret-storage.xml`。
//!
//! core 的 `jetbrains` 模块把「运行探测 / 关闭 / 重开 / XML 读写」全部做成私有，且入口
//! `switch_account` 依赖 `~/.wb-switch/accounts.json`。按本片约束，这里**按同一格式自实现**：
//!
//! - 目标发现：`<config root>/<产品><版本>/` + `plugins/coding-copilot*` 存在；
//! - 载荷：`vscode_ext::build_ext_session_json`（core 的公开格式函数，与上游 JetBrains 端同源）；
//! - 写入：upsert key `Tencent-Cloud.coding-copilot.new.accessToken`，其余 Entry 原样保留，
//!   XML 结构与 JDOM 展平后的形态逐字一致（`<application><component name="SecretStorage">`）；
//! - 备份：写入前的文件内容留在**内存**（不写 `.wb-switch-bak`，不落旧应用目录）。
//!
//! 运行中的 IDE 由 [`JetbrainsControl`] 处理：只关「能映射到配置目录」的实例
//! （`product-info.json#dataDirectoryName`），映射不到的一律不动并在结果里提示。

use std::path::{Path, PathBuf};
use std::sync::Arc;

use serde_json::{json, Value};

use wb_switch_core::modules::vscode_ext;

use crate::model::SwitchInput;
use crate::switch::client::{ClientControl, JetbrainsControl, PrepareError};
use crate::switch::RunError;

/// 插件写入 `SecretStorage` 的会话 key（与 VS Code 扩展同 key）。
pub(crate) const SECRET_KEY: &str = "Tencent-Cloud.coding-copilot.new.accessToken";
/// 插件配置目录名前缀（marketplace zip 顶层目录）。
const PLUGIN_DIR_PREFIX: &str = "coding-copilot";
/// secret 存储文件相对配置目录的路径。
const SECRET_RELATIVE: &str = "options/secret-storage.xml";
/// 受支持产品（配置目录 / `product-info.json#dataDirectoryName` 前缀）。
const PRODUCT_PREFIXES: [&str; 4] = ["IntelliJIdea", "IdeaIC", "PyCharm", "PyCharmCE"];

/// 机型相关依赖：配置根覆盖（测试沙箱）+ 进程控制（测试注入假实现）。
pub struct Deps {
    /// 覆盖 JetBrains 配置根；`None` = 按平台默认解析。
    pub config_root: Option<PathBuf>,
    pub control: Arc<dyn ClientControl>,
}

impl Deps {
    pub fn production() -> Self {
        Self {
            config_root: None,
            control: Arc::new(JetbrainsControl::new()),
        }
    }
}

/// JetBrains 配置根：Windows `%APPDATA%\JetBrains`、macOS
/// `~/Library/Application Support/JetBrains`、Linux `$XDG_CONFIG_HOME/JetBrains`。
pub fn config_root() -> Option<PathBuf> {
    #[cfg(target_os = "macos")]
    {
        Some(wb_switch_core::modules::config::home_dir().join("Library/Application Support/JetBrains"))
    }
    #[cfg(target_os = "windows")]
    {
        dirs::data_dir().map(|dir| dir.join("JetBrains"))
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        dirs::config_dir().map(|dir| dir.join("JetBrains"))
    }
}

/// 一个可写入的 IDE 配置目录。
#[derive(Debug, Clone)]
pub struct Target {
    /// 配置目录名（如 `IntelliJIdea2025.3`），同时作为报告里的标识。
    pub name: String,
    pub config_dir: PathBuf,
}

/// 扫描配置根：只看「装了 CodeBuddy 插件」的受支持产品。
pub fn list_targets(root: &Path) -> Vec<Target> {
    let Ok(entries) = std::fs::read_dir(root) else {
        return Vec::new();
    };
    let mut targets: Vec<Target> = entries
        .flatten()
        .filter(|entry| entry.path().is_dir())
        .filter_map(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            if !is_supported_config_dir_name(&name) {
                return None;
            }
            let config_dir = entry.path();
            plugin_dir(&config_dir)?;
            Some(Target { name, config_dir })
        })
        .collect();
    targets.sort_by(|left, right| left.name.cmp(&right.name));
    targets
}

/// 配置目录名是否属于受支持产品：前缀 + 纯版本号后缀（`2026.2` 形态）。
fn is_supported_config_dir_name(name: &str) -> bool {
    PRODUCT_PREFIXES.iter().any(|prefix| {
        let Some(suffix) = name.strip_prefix(prefix) else {
            return false;
        };
        !suffix.is_empty()
            && suffix
                .chars()
                .all(|character| character.is_ascii_digit() || character == '.')
            && suffix
                .chars()
                .next_back()
                .is_some_and(|character| character.is_ascii_digit())
    })
}

/// `<配置目录>/plugins/` 下是否存在 CodeBuddy 插件安装目录。
fn plugin_dir(config_dir: &Path) -> Option<PathBuf> {
    let entries = std::fs::read_dir(config_dir.join("plugins")).ok()?;
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with(PLUGIN_DIR_PREFIX) && entry.path().is_dir() {
            return Some(entry.path());
        }
    }
    None
}

pub(crate) fn secret_path_for(config_dir: &Path) -> PathBuf {
    config_dir.join(SECRET_RELATIVE)
}

// ---------------------------------------------------------------------------
// secret-storage.xml：JDOM 展平格式的读写（与上游逐字符一致）
// ---------------------------------------------------------------------------

fn xml_escape_attr(value: &str) -> String {
    let mut out = String::with_capacity(value.len() + 16);
    for character in value.chars() {
        match character {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            '\n' => out.push_str("&#10;"),
            '\r' => out.push_str("&#13;"),
            '\t' => out.push_str("&#9;"),
            other => out.push(other),
        }
    }
    out
}

fn xml_unescape_attr(value: &str) -> String {
    if !value.contains('&') {
        return value.to_string();
    }
    let mut out = String::with_capacity(value.len());
    let chars: Vec<char> = value.chars().collect();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] != '&' {
            out.push(chars[index]);
            index += 1;
            continue;
        }
        let limit = (index + 12).min(chars.len());
        let Some(semicolon) = chars[index + 1..limit].iter().position(|&c| c == ';') else {
            out.push('&');
            index += 1;
            continue;
        };
        let entity: String = chars[index + 1..index + 1 + semicolon].iter().collect();
        let decoded = match entity.as_str() {
            "amp" => Some('&'),
            "lt" => Some('<'),
            "gt" => Some('>'),
            "quot" => Some('"'),
            "apos" => Some('\''),
            hex if hex.starts_with("#x") || hex.starts_with("#X") => {
                u32::from_str_radix(&hex[2..], 16).ok().and_then(char::from_u32)
            }
            dec if dec.starts_with('#') => dec[1..].parse::<u32>().ok().and_then(char::from_u32),
            _ => None,
        };
        match decoded {
            Some(character) => {
                out.push(character);
                index += semicolon + 2;
            }
            None => {
                out.push('&');
                index += 1;
            }
        }
    }
    out
}

fn entry_attr(fragment: &str, attr: &str) -> Option<String> {
    let needle = format!("{attr}=\"");
    let start = fragment.find(&needle)? + needle.len();
    let rest = &fragment[start..];
    let end = rest.find('"')?;
    Some(xml_unescape_attr(&rest[..end]))
}

/// 解析全部 `<Entry key value />`（保持文件顺序）。
pub fn parse_secret_entries(content: &str) -> Vec<(String, String)> {
    let mut entries = Vec::new();
    let mut rest = content;
    while let Some(position) = rest.find("<Entry ") {
        rest = &rest[position..];
        let Some(end) = rest.find("/>").map(|end| end + 2) else {
            break;
        };
        let fragment = &rest[..end];
        if let (Some(key), Some(value)) = (
            entry_attr(fragment, "key"),
            entry_attr(fragment, "value"),
        ) {
            entries.push((key, value));
        }
        rest = &rest[end..];
    }
    entries
}

/// 序列化为 JetBrains 平台真实写盘形态（`<application><component name="SecretStorage">`）。
pub fn serialize_secret_entries(entries: &[(String, String)]) -> String {
    let mut out = String::from(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<application>\n  <component name=\"SecretStorage\">\n    <Scores>\n",
    );
    for (key, value) in entries {
        out.push_str(&format!(
            "      <Entry key=\"{}\" value=\"{}\" />\n",
            xml_escape_attr(key),
            xml_escape_attr(value)
        ));
    }
    out.push_str("    </Scores>\n  </component>\n</application>\n");
    out
}

/// 读取会话 secret（无文件 / 无该 key → `None`）。
pub fn read_secret(config_dir: &Path) -> Result<Option<String>, String> {
    let path = secret_path_for(config_dir);
    if !path.exists() {
        return Ok(None);
    }
    let content = std::fs::read_to_string(&path)
        .map_err(|error| format!("读取 {} 失败: {error}", path.display()))?;
    Ok(parse_secret_entries(&content)
        .into_iter()
        .find(|(key, _)| key == SECRET_KEY)
        .map(|(_, value)| value))
}

/// 写入前的内存还原点。
#[derive(Debug, Default)]
pub struct Backup {
    /// 文件原文；`None` = 写之前没有这个文件。
    pub previous: Option<String>,
}

impl Backup {
    fn capture(config_dir: &Path) -> Result<Self, String> {
        let path = secret_path_for(config_dir);
        if !path.exists() {
            return Ok(Self { previous: None });
        }
        let previous = std::fs::read_to_string(&path)
            .map_err(|error| format!("读取 {} 失败: {error}", path.display()))?;
        Ok(Self {
            previous: Some(previous),
        })
    }

    /// 回滚到写入前状态（没有旧文件就删掉新写的文件）。
    fn restore(&self, config_dir: &Path) {
        let path = secret_path_for(config_dir);
        match &self.previous {
            Some(content) => {
                let _ = wb_switch_core::modules::config::atomic_write(&path, content);
            }
            None => {
                let _ = std::fs::remove_file(&path);
            }
        }
    }
}

/// upsert 会话 secret：目标 key 已存在则原位替换，不存在则追加；其余 Entry 原样保留。
pub fn write_secret(config_dir: &Path, value: &str) -> Result<PathBuf, String> {
    let path = secret_path_for(config_dir);
    let mut entries = if path.exists() {
        let content = std::fs::read_to_string(&path)
            .map_err(|error| format!("读取 {} 失败: {error}", path.display()))?;
        parse_secret_entries(&content)
    } else {
        Vec::new()
    };
    match entries.iter_mut().find(|(key, _)| key == SECRET_KEY) {
        Some(slot) => slot.1 = value.to_string(),
        None => entries.push((SECRET_KEY.to_string(), value.to_string())),
    }
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|error| error.to_string())?;
    }
    wb_switch_core::modules::config::atomic_write(&path, &serialize_secret_entries(&entries))
        .map_err(|error| format!("写入 {} 失败: {error}", path.display()))?;
    Ok(path)
}

// ---------------------------------------------------------------------------
// 切号
// ---------------------------------------------------------------------------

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

    // ① 发现目标（先校验，再关 IDE）。
    let root = match &deps.config_root {
        Some(root) => root.clone(),
        None => config_root().ok_or_else(|| {
            RunError::client_not_installed("无法定位 JetBrains 配置目录（当前平台不支持或未安装）")
        })?,
    };
    let targets = list_targets(&root);
    if targets.is_empty() {
        return Err(RunError::client_not_installed(format!(
            "未找到已安装 CodeBuddy 插件的 JetBrains IDE（{}）。请先在 IDEA / PyCharm 中安装「Tencent Cloud CodeBuddy」插件后重试",
            root.display()
        ))
        .with_details(json!({ "configRoot": root.to_string_lossy() })));
    }

    // ② 关闭决策 + 执行。
    progress(15, "正在检查 JetBrains IDE 运行状态…");
    let prepared = deps
        .control
        .prepare(restart)
        .map_err(|error| prepare_error(error, &root))?;

    // ③ 逐个写入（每个目标独立读旧值 merge；写前在内存留还原点）。
    let account = input.account.to_core_account();
    let mut written: Vec<Value> = Vec::new();
    let mut backups: Vec<(PathBuf, Backup)> = Vec::new();
    for (index, target) in targets.iter().enumerate() {
        let percent = 30 + (index as u32 * 50) / targets.len().max(1) as u32;
        progress(percent, &format!("正在写入 {} 的插件登录态…", target.name));
        let existing = match read_secret(&target.config_dir) {
            Ok(value) => value,
            Err(error) => {
                rollback(&backups);
                return Err(RunError::client_state_error(format!(
                    "读取 {} 既有登录态失败：{error}",
                    target.name
                ))
                .with_details(json!({ "configDir": target.name })));
            }
        };
        let backup = match Backup::capture(&target.config_dir) {
            Ok(backup) => backup,
            Err(error) => {
                rollback(&backups);
                return Err(RunError::io_error(format!(
                    "备份 {} 的 secret-storage.xml 失败：{error}",
                    target.name
                ))
                .with_details(json!({ "configDir": target.name })));
            }
        };
        let payload = vscode_ext::build_ext_session_json(&account, existing.as_deref());
        let path = match write_secret(&target.config_dir, &payload) {
            Ok(path) => path,
            Err(error) => {
                backup.restore(&target.config_dir);
                rollback(&backups);
                return Err(RunError::io_error(format!(
                    "写入 {} 的插件登录态失败：{error}",
                    target.name
                ))
                .with_details(json!({ "configDir": target.name })));
            }
        };
        // 写后校验：读回必须与写入一致（XML 转义/顺序问题会在这里暴露）。
        let read_back = read_secret(&target.config_dir).ok().flatten();
        if read_back.as_deref() != Some(payload.as_str()) {
            backup.restore(&target.config_dir);
            rollback(&backups);
            return Err(RunError::io_error(format!(
                "{} 的插件登录态写后校验失败，已回滚为原值",
                target.name
            ))
            .with_details(json!({ "configDir": target.name })));
        }
        written.push(json!({
            "configDir": target.name,
            "secretPath": path.to_string_lossy(),
            "previousPresent": backup.previous.is_some(),
            "backup": "in-memory",
        }));
        backups.push((target.config_dir.clone(), backup));
    }

    // ④ 重开（仅当本次由我们关掉）。
    let mut restarted = false;
    let mut relaunch_error: Option<String> = None;
    if prepared.closed {
        progress(90, "正在重新打开 JetBrains IDE…");
        match deps.control.relaunch() {
            Ok(()) => restarted = true,
            Err(error) => relaunch_error = Some(error),
        }
    }

    progress(100, "JetBrains IDE 插件登录态已更新");
    Ok(json!({
        "ok": true,
        "target": "jetbrains",
        "variant": input.account.variant().as_str(),
        "uidMasked": input.account.uid_masked(),
        "nickname": input.account.nickname.clone().unwrap_or_default(),
        "configRoot": root.to_string_lossy(),
        "written": written,
        "secretKey": SECRET_KEY,
        "restart": restart,
        "closedByUs": prepared.closed,
        "restarted": restarted,
        "relaunchError": relaunch_error,
        "restartRequired": !restart || (prepared.closed && !restarted),
    }))
}

fn rollback(backups: &[(PathBuf, Backup)]) {
    for (config_dir, backup) in backups {
        backup.restore(config_dir);
    }
}

fn prepare_error(error: PrepareError, root: &Path) -> RunError {
    match error {
        PrepareError::Running => RunError::client_running(format!(
                "检测到 JetBrains IDE（IDEA / PyCharm）正在运行（{}）。请勾选重启，或先完全退出后再切换，否则写入会被 IDE 覆盖",
                root.display()
            ),
        )
        .with_details(json!({ "stage": "prepare", "reason": "running" })),
        PrepareError::Close(message) => {
            RunError::process_error(format!("关闭 JetBrains IDE 失败：{message}"))
                .with_details(json!({ "stage": "close" }))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xml_roundtrip_keeps_other_entries_and_escapes_values() {
        let existing = serialize_secret_entries(&[
            ("keep.me".to_string(), "keep-value".to_string()),
            (SECRET_KEY.to_string(), "old".to_string()),
        ]);
        let entries = parse_secret_entries(&existing);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[1].1, "old");

        let tricky = "a&b\"c<d>e'f\ng";
        let serialized = serialize_secret_entries(&[(SECRET_KEY.to_string(), tricky.to_string())]);
        assert!(serialized.contains("&amp;"));
        let parsed = parse_secret_entries(&serialized);
        assert_eq!(parsed[0].1, tricky, "转义必须可逆");
    }

    #[test]
    fn supported_config_dir_names_follow_product_prefix_and_version() {
        assert!(is_supported_config_dir_name("IntelliJIdea2025.3"));
        assert!(is_supported_config_dir_name("PyCharm2026.2"));
        assert!(is_supported_config_dir_name("IdeaIC2024.1"));
        assert!(!is_supported_config_dir_name("PyCharm2026.2-backup"));
        assert!(!is_supported_config_dir_name("IntelliJIdea"));
        assert!(!is_supported_config_dir_name("GoLand2025.3"));
    }

    #[test]
    fn serialize_matches_platform_shape() {
        let xml = serialize_secret_entries(&[]);
        assert!(xml.starts_with("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"));
        assert!(xml.contains("<component name=\"SecretStorage\">"));
        assert!(xml.contains("<Scores>"));
        assert!(xml.trim_end().ends_with("</application>"));
    }
}
