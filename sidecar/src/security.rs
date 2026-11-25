//! sidecar 安全层：可选鉴权、会话 id 校验、roots 策略、路径逃逸防护与错误体脱敏。
//!
//! 三件事各管一段，互相独立：
//!
//! 1. **鉴权**（`OFA_SIDECAR_TOKEN`）：设置后除 `GET /health` 外全部端点要求
//!    `X-OFA-Sidecar-Token`，比较用「先 SHA-256 再逐字节异或折叠」的恒时实现
//!    （长度差异不产生短路）；未设置时保持本地开发现状，启动时打 warning。
//! 2. **输入校验**：会话 id 只允许 `^[A-Za-z0-9_-]{1,128}$`；请求给的 `roots` 必须落在
//!    用户目录下（或 `OFA_SIDECAR_ALLOW_ROOTS` 显式列出的前缀内）。
//! 3. **路径包含**：所有由客户端数据根拼出来的路径在读写前都做 canonicalize 后的
//!    前缀校验，挡住 `../` 与符号链接逃逸；错误体里不出现完整路径（统一脱敏成 `<path>`）。
//!
//! 这里**只做 sidecar 层校验**，不改 vendor 的 `wb-switch-core`。

use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use axum::http::HeaderName;
use serde_json::Value;

use crate::error::ApiError;

/// 鉴权头名称（大小写不敏感，HTTP 头本身如此）。
pub const TOKEN_HEADER: &str = "x-ofa-sidecar-token";

/// 放行名单环境变量（分号分隔的绝对路径前缀，仅供测试/显式例外）。
pub const ALLOW_ROOTS_ENV: &str = "OFA_SIDECAR_ALLOW_ROOTS";

/// 鉴权 token 环境变量。
pub const TOKEN_ENV: &str = "OFA_SIDECAR_TOKEN";

/// 会话 id 最大长度。
pub const MAX_SESSION_ID_LEN: usize = 128;

/// 安全配置（进程启动时读一次环境变量；测试可直接构造）。
#[derive(Debug, Clone)]
pub struct SecurityConfig {
    token: Option<String>,
    allowed_roots: Vec<PathBuf>,
    home: PathBuf,
}

impl SecurityConfig {
    /// 从环境变量读取（生产入口）。
    pub fn from_env() -> Self {
        let token = std::env::var(TOKEN_ENV)
            .ok()
            .map(|value| value.trim().to_string())
            .filter(|value| !value.is_empty());
        let allowed_roots = std::env::var(ALLOW_ROOTS_ENV)
            .ok()
            .map(|value| split_roots(&value))
            .unwrap_or_default();
        Self {
            token,
            allowed_roots,
            home: user_home(),
        }
    }

    /// 本地开发默认：无 token、无额外允许根（roots 仍限制在用户目录下）。
    pub fn permissive() -> Self {
        Self {
            token: None,
            allowed_roots: Vec::new(),
            home: user_home(),
        }
    }

    /// 测试/显式配置：指定 token。
    pub fn with_token(mut self, token: impl Into<String>) -> Self {
        self.token = Some(token.into());
        self
    }

    /// 测试/显式配置：追加放行前缀。
    pub fn with_allowed_roots(mut self, roots: Vec<PathBuf>) -> Self {
        self.allowed_roots = roots;
        self
    }

    /// 覆盖 home（测试用；避免依赖真实 `%USERPROFILE%`）。
    pub fn with_home(mut self, home: impl Into<PathBuf>) -> Self {
        self.home = home.into();
        self
    }

    pub fn token(&self) -> Option<&str> {
        self.token.as_deref()
    }

    pub fn auth_enabled(&self) -> bool {
        self.token.is_some()
    }

    pub fn home(&self) -> &Path {
        &self.home
    }

    /// 校验请求里的 roots：解析后必须位于 home 下，或命中放行前缀。
    pub fn validate_roots(&self, roots: &[PathBuf]) -> Result<(), ApiError> {
        for root in roots {
            if !self.root_allowed(root) {
                // 不回显路径全文：只说明「越界」。
                return Err(ApiError::invalid_request(
                    "roots 超出允许范围：数据根必须位于用户目录下（或由 OFA_SIDECAR_ALLOW_ROOTS 显式放行）",
                ));
            }
        }
        Ok(())
    }

    fn root_allowed(&self, root: &Path) -> bool {
        let resolved = match resolve_existing_prefix(root) {
            Ok(path) => path,
            Err(_) => return false,
        };
        // home 也要 canonicalize：Windows 上 canonicalize 会带 `\?\` 前缀，
        // 直接和原始 home 比较会误判成「不在用户目录下」。
        let home = resolve_existing_prefix(&self.home).unwrap_or_else(|_| self.home.clone());
        if contains(&resolved, &home) {
            return true;
        }
        self.allowed_roots.iter().any(|allowed| {
            resolve_existing_prefix(allowed)
                .map(|prefix| contains(&resolved, &prefix))
                .unwrap_or(false)
        })
    }
}

/// 默认配置（生产入口用）。
pub fn production_config() -> Arc<SecurityConfig> {
    Arc::new(SecurityConfig::from_env())
}

/// 恒时比较：先各自 SHA-256，再逐字节异或折叠（长度信息不通过提前返回泄漏）。
pub fn constant_time_eq(expected: &str, provided: &str) -> bool {
    use sha2::{Digest, Sha256};
    let mut left = Sha256::new();
    left.update(expected.as_bytes());
    let left = left.finalize();
    let mut right = Sha256::new();
    right.update(provided.as_bytes());
    let right = right.finalize();
    let mut diff = 0u8;
    for (a, b) in left.iter().zip(right.iter()) {
        diff |= a ^ b;
    }
    diff == 0
}

/// `X-OFA-Sidecar-Token`。
pub fn token_header() -> HeaderName {
    HeaderName::from_static(TOKEN_HEADER)
}

/// 会话 id 白名单校验：`^[A-Za-z0-9_-]{1,128}$`。
pub fn validate_session_id(raw: &str) -> Result<&str, ApiError> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.len() > MAX_SESSION_ID_LEN {
        return Err(ApiError::invalid_request(format!(
            "会话 id 非法：长度必须在 1..={MAX_SESSION_ID_LEN} 之间"
        )));
    }
    // 逐字符判定（不用正则依赖）：拒绝 `/`、`\`、`.`、`:`、NUL 等一切非白名单字符。
    if !trimmed
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    {
        return Err(ApiError::invalid_request(
            "会话 id 非法：只允许字母、数字、下划线与连字符",
        ));
    }
    Ok(trimmed)
}

/// 路径包含校验：`candidate` 解析后必须仍在 `root` 内。
///
/// 解析口径：对「已存在的最深祖先」做 canonicalize（会把符号链接解析成真实位置），
/// 再拼回尚不存在的尾部。因此 `../` 与「指向外部的符号链接」都会落到 root 之外。
pub fn ensure_inside(root: &Path, candidate: &Path) -> Result<(), ApiError> {
    check_inside(root, candidate).map_err(ApiError::invalid_request)
}

/// [`ensure_inside`] 的字符串版本（供会话适配器映射到各自的错误类型）。
pub fn check_inside(root: &Path, candidate: &Path) -> Result<(), String> {
    let canonical_root = resolve_existing_prefix(root)
        .map_err(|_| "会话数据根不可用（无法解析真实路径）".to_string())?;
    let canonical_candidate = resolve_existing_prefix(candidate)
        .map_err(|_| "目标路径不可用（无法解析真实路径）".to_string())?;
    if contains(&canonical_candidate, &canonical_root) {
        Ok(())
    } else {
        Err("路径越界：拒绝访问客户端数据根之外的位置".to_string())
    }
}

/// 解析「已存在的最深祖先 + 剩余尾部」，不要求整条路径都存在。
pub fn resolve_existing_prefix(path: &Path) -> Result<PathBuf, String> {
    let mut current = path.to_path_buf();
    let mut remainder: Vec<std::ffi::OsString> = Vec::new();
    loop {
        match std::fs::canonicalize(&current) {
            Ok(canonical) => {
                let mut resolved = canonical;
                for part in remainder.iter().rev() {
                    resolved.push(part);
                }
                return Ok(resolved);
            }
            Err(_) => {
                let Some(name) = current.file_name().map(|name| name.to_os_string()) else {
                    return Err(format!("无法解析路径：{}", path.display()));
                };
                // 相对路径里出现 `..` / `.` 时不允许继续上溯拼接，直接判定失败。
                if !is_plain_component(Path::new(&name)) {
                    return Err("路径包含非法段".to_string());
                }
                remainder.push(name);
                if !current.pop() {
                    return Err(format!("无法解析路径：{}", path.display()));
                }
            }
        }
    }
}

fn is_plain_component(component: &Path) -> bool {
    match component.components().next() {
        Some(Component::Normal(_)) => true,
        _ => false,
    }
}

/// `path` 是否在 `root` 内（按组件比较，避免 `C:\a` 前缀命中 `C:\ab`）。
fn contains(path: &Path, root: &Path) -> bool {
    path.starts_with(root)
}

fn split_roots(raw: &str) -> Vec<PathBuf> {
    raw.split(';')
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .map(PathBuf::from)
        .collect()
}

/// 用户目录：`USERPROFILE` → `HOME` → 平台默认。
fn user_home() -> PathBuf {
    std::env::var_os("USERPROFILE")
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("HOME")
                .filter(|value| !value.is_empty())
                .map(PathBuf::from)
        })
        .or_else(dirs::home_dir)
        .unwrap_or_else(|| PathBuf::from("."))
}

// ---------------------------------------------------------------------------
// 错误体脱敏
// ---------------------------------------------------------------------------

/// 把文本里的绝对路径替换成 `<path>`（不泄露路径全名）。
///
/// 覆盖三种形态：Windows 盘符路径、UNC 路径、POSIX 绝对路径（至少两段，避免误伤 `和/或`）。
pub fn mask_paths(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut index = 0;
    while index < chars.len() {
        if starts_path(&chars, index) {
            let mut end = index;
            while end < chars.len() && !is_path_terminator(chars[end]) {
                end += 1;
            }
            out.push_str("<path>");
            index = end;
            continue;
        }
        out.push(chars[index]);
        index += 1;
    }
    out
}

fn is_path_terminator(character: char) -> bool {
    character.is_whitespace()
        || matches!(
            character,
            '）' | ')' | '，' | ',' | '；' | ';' | '"' | '\'' | '。' | '：' | ']' | '}' | '>'
        )
}

/// 判断从 `index` 起是不是一个绝对路径的起点。
fn starts_path(chars: &[char], index: usize) -> bool {
    let at_token_start = index == 0
        || chars[index - 1].is_whitespace()
        || matches!(
            chars[index - 1],
            '（' | '(' | '：' | ':' | '"' | '\'' | '=' | '，' | ',' | '；' | ';'
        );
    if !at_token_start {
        return false;
    }
    // Windows 盘符：`C:\` / `C:/`
    if chars[index].is_ascii_alphabetic()
        && chars.get(index + 1) == Some(&':')
        && matches!(chars.get(index + 2), Some('\\') | Some('/'))
    {
        return true;
    }
    // UNC：`\\server\share`
    if chars[index] == '\\'
        && chars.get(index + 1) == Some(&'\\')
        && chars.get(index + 2).is_some_and(|c| c.is_ascii_alphanumeric())
    {
        return true;
    }
    // POSIX：`/a/b`（至少两段，避免 `/v1`、`和/或` 这类误判）
    if chars[index] == '/'
        && chars
            .get(index + 1)
            .is_some_and(|c| c.is_ascii_alphanumeric() || *c == '.' || *c == '~')
        && chars[index + 1..]
            .iter()
            .take_while(|c| !is_path_terminator(**c))
            .any(|c| *c == '/')
    {
        return true;
    }
    false
}

/// 深度脱敏 JSON 里的字符串（错误 details 用）。
pub fn mask_paths_in_json(value: &Value) -> Value {
    match value {
        Value::String(text) => Value::String(mask_paths(text)),
        Value::Array(items) => Value::Array(items.iter().map(mask_paths_in_json).collect()),
        Value::Object(map) => Value::Object(
            map.iter()
                .map(|(key, item)| (key.clone(), mask_paths_in_json(item)))
                .collect(),
        ),
        other => other.clone(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn session_id_accepts_uuid_hex_and_underscores() {
        assert!(validate_session_id("11111111-2222-3333-4444-555555555555").is_ok());
        assert!(validate_session_id("0123456789abcdef0123456789abcdef").is_ok());
        assert!(validate_session_id("abc_DEF-123_").is_ok());
        assert!(validate_session_id("  abc  ").is_ok(), "前后空白允许被裁剪");
    }

    #[test]
    fn session_id_rejects_traversal_absolute_and_control_chars() {
        for bad in [
            "../evil",
            "..\\evil",
            "a/b",
            "a\\b",
            "C:\\Windows\\system32",
            "/etc/passwd",
            "abc\0def",
            "a.b",
            "..",
            ".",
            "",
            "   ",
            "a b",
        ] {
            assert!(validate_session_id(bad).is_err(), "应拒绝 {bad:?}");
        }
        let too_long = "a".repeat(MAX_SESSION_ID_LEN + 1);
        assert!(validate_session_id(&too_long).is_err());
        assert!(validate_session_id(&"a".repeat(MAX_SESSION_ID_LEN)).is_ok());
    }

    #[test]
    fn constant_time_eq_matches_plain_equality() {
        assert!(constant_time_eq("secret-token", "secret-token"));
        assert!(!constant_time_eq("secret-token", "secret-tokeN"));
        assert!(!constant_time_eq("secret-token", "secret-token-longer"));
        assert!(!constant_time_eq("", "x"));
        assert!(constant_time_eq("", ""));
    }

    #[test]
    fn mask_paths_hides_windows_posix_and_unc_paths() {
        let masked = mask_paths(
            "写入失败（C:\\Users\\alice\\AppData\\Roaming\\Code）：请重试 /usr/local/secret 与 \\\\srv\\share\\x",
        );
        assert!(!masked.contains("alice"), "{masked}");
        assert!(!masked.contains("AppData"), "{masked}");
        assert!(!masked.contains("/usr/local"), "{masked}");
        assert!(!masked.contains("srv\\share"), "{masked}");
        assert!(masked.contains("<path>"), "{masked}");
        // 普通文案不受影响。
        assert_eq!(mask_paths("只在 Windows 实现，和/或稍后重试"), "只在 Windows 实现，和/或稍后重试");
    }

    #[test]
    fn roots_must_stay_inside_home() {
        let home = std::env::temp_dir();
        let config = SecurityConfig::permissive().with_home(home.clone());
        let inside = home.join("ofa-sidecar-tests-root");
        assert!(config.validate_roots(&[inside]).is_ok());

        let outside = if cfg!(windows) {
            PathBuf::from("C:\\Windows\\System32")
        } else {
            PathBuf::from("/etc")
        };
        let error = config.validate_roots(&[outside]).unwrap_err();
        assert_eq!(error.code, "invalid_request");
        assert!(!error.message.contains("System32"), "错误体不得回显路径：{}", error.message);
    }

    #[test]
    fn allow_list_permits_explicit_outside_roots() {
        let outside = std::env::temp_dir().join("ofa-sidecar-outside-root");
        let config = SecurityConfig::permissive()
            .with_home(std::env::temp_dir().join("not-my-home"))
            .with_allowed_roots(vec![outside.clone()]);
        assert!(config.validate_roots(&[outside]).is_ok());
    }

    #[test]
    fn ensure_inside_blocks_relative_escape() {
        let root = std::env::temp_dir().join("ofa-sidecar-guard-root");
        std::fs::create_dir_all(&root).unwrap();
        assert!(ensure_inside(&root, &root.join("sub").join("file.json")).is_ok());
        let escaped = root.join("..").join("outside.json");
        assert!(ensure_inside(&root, &escaped).is_err());
        std::fs::remove_dir_all(root).ok();
    }
}
