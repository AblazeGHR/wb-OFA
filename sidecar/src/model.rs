//! 请求 / 响应模型（与 `docs/API_CONTRACT.md` §6 对齐）。
//!
//! 安全要点：`AccountPayload` 含明文凭据，**手写 `Debug`** 让它在任何 `{:?}` 场景下
//! 都只输出 `<redacted>`；它也刻意不实现 `Serialize`，防止请求体被回显进任务结果。

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use wb_switch_core::modules::variant::WbVariant;

/// 切换目标（与主服务 `POST /api/switch` 的 `target` 一致）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Target {
    Workbuddy,
    Ide,
    Cli,
    Vscode,
    Jetbrains,
    All,
}

impl Target {
    /// 解析目标名；未知返回 `None`（由调用方给出 `invalid_request`）。
    ///
    /// 同时接受几个常见别名，避免主服务侧写 `codebuddy_ide` / `code_cli` 时被拒。
    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "workbuddy" | "workbuddy_desktop" | "desktop" => Some(Self::Workbuddy),
            "ide" | "codebuddy_ide" | "codebuddy-ide" => Some(Self::Ide),
            "cli" | "codebuddy_cli" | "codebuddy-cli" => Some(Self::Cli),
            "vscode" | "vscode_ext" | "vscode-ext" => Some(Self::Vscode),
            "jetbrains" => Some(Self::Jetbrains),
            "all" => Some(Self::All),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Workbuddy => "workbuddy",
            Self::Ide => "ide",
            Self::Cli => "cli",
            Self::Vscode => "vscode",
            Self::Jetbrains => "jetbrains",
            Self::All => "all",
        }
    }

    /// 当前平台是否已实现该目标的切号（未实现时 `POST /switch` 返回 `not_supported`）。
    ///
    /// - `workbuddy`：core 的 auth_file + process 已跨平台实现；
    /// - 其余目标（含 `all` 扇出）：按本片要求只在 Windows 实现，非 Windows 明确报错。
    pub fn implemented(self) -> bool {
        match self {
            Self::Workbuddy => true,
            Self::Ide | Self::Cli | Self::Vscode | Self::Jetbrains | Self::All => cfg!(windows),
        }
    }

    /// `target=all` 的扇出顺序；其它目标返回只含自己的切片。
    pub fn sub_targets(self) -> Vec<Target> {
        match self {
            Self::All => vec![
                Target::Workbuddy,
                Target::Ide,
                Target::Cli,
                Target::Vscode,
                Target::Jetbrains,
            ],
            other => vec![other],
        }
    }
}

/// 切换选项。
#[derive(Debug, Clone, Copy, Deserialize, Serialize)]
pub struct SwitchOptions {
    /// 是否关闭并重启客户端；缺省 `true`（与主服务契约一致）。
    #[serde(default)]
    pub restart: Option<bool>,
}

impl Default for SwitchOptions {
    fn default() -> Self {
        Self { restart: None }
    }
}

impl SwitchOptions {
    pub fn restart_enabled(&self) -> bool {
        self.restart.unwrap_or(true)
    }
}

/// 请求体里的账号（由主服务解密后传入，sidecar 只在内存中使用）。
#[derive(Clone, Deserialize)]
pub struct AccountPayload {
    pub id: String,
    #[serde(default)]
    pub variant: Option<String>,
    #[serde(default)]
    pub nickname: Option<String>,
    #[serde(rename = "accessToken", default)]
    pub access_token: String,
    #[serde(rename = "refreshToken", default)]
    pub refresh_token: Option<String>,
    /// 毫秒时间戳 / 秒时间戳 / RFC 3339 字符串三种形态都接受。
    #[serde(rename = "expiresAt", default)]
    pub expires_at: Option<Value>,
    /// 客户端原始登录态 JSON（`{"account":{...},"auth":{...}}`）。
    #[serde(default)]
    pub raw: Option<Value>,
}

impl fmt::Debug for AccountPayload {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("AccountPayload")
            .field("id", &self.id)
            .field("variant", &self.variant)
            .field("nickname", &self.nickname)
            .field("access_token", &crate::logging::REDACTED)
            .field(
                "refresh_token",
                &self.refresh_token.as_ref().map(|_| crate::logging::REDACTED),
            )
            .field("expires_at", &self.expires_at)
            .field("raw", &self.raw.as_ref().map(|_| "<client-raw>"))
            .finish()
    }
}

impl AccountPayload {
    /// 校验必要字段；返回人可读的失败原因。
    pub fn validate(&self) -> Result<(), String> {
        if self.id.trim().is_empty() {
            return Err("account.id 不能为空".to_string());
        }
        if self.access_token.trim().is_empty() {
            return Err("account.accessToken 不能为空".to_string());
        }
        if self.access_token.trim() == "Bearer" {
            return Err("account.accessToken 不能是空的 Bearer".to_string());
        }
        Ok(())
    }

    /// 档位（缺省国内版，与 core `WbVariant::parse` 的向后兼容口径一致）。
    pub fn variant(&self) -> WbVariant {
        WbVariant::parse(self.variant.as_deref())
    }

    /// 明文凭据清单（登记给日志脱敏层；含 `raw` 里的 token 字段）。
    pub fn secrets(&self) -> Vec<String> {
        let mut out = vec![strip_bearer(&self.access_token).to_string()];
        if let Some(refresh) = &self.refresh_token {
            out.push(strip_bearer(refresh).to_string());
        }
        if let Some(raw) = &self.raw {
            collect_raw_secrets(raw, &mut out);
        }
        out.retain(|item| !item.trim().is_empty());
        out
    }

    /// 转换成 core 认的「账号库记录」形状（`auth_file::build_*` 的输入）。
    ///
    /// core 的写入函数只读这些字段，因此这里构造的内存对象可以完全替代账号库记录：
    /// 不需要、也不会碰 `~/.wb-switch/accounts.json`。
    pub fn to_core_account(&self) -> Value {
        let variant = self.variant();
        let raw = self.raw.clone().unwrap_or_else(|| json!({}));
        let raw_auth = raw.get("auth").filter(|value| value.is_object()).cloned();
        let profile = raw
            .get("account")
            .filter(|value| value.is_object())
            .cloned()
            .unwrap_or_else(|| json!({}));

        let uid = first_text(&profile, &["uid"])
            .or_else(|| first_text(&raw, &["uid", "userId", "uidMasked"]))
            .unwrap_or_default();
        let domain = first_text(&raw, &["domain"])
            .or_else(|| raw_auth.as_ref().and_then(|a| first_text(a, &["domain"])))
            .unwrap_or_else(|| variant.codebuddy_domain().to_string());
        let token_type = raw_auth
            .as_ref()
            .and_then(|a| first_text(a, &["tokenType", "token_type"]))
            .unwrap_or_else(|| "Bearer".to_string());

        // `build_auth_obj` 只认 `auth_raw.auth`：raw 若是完整登录态就原样传，
        // 若本身就是 auth 对象（顶层带 accessToken）则补一层 `auth`。
        let auth_raw = if raw_auth.is_some() {
            raw.clone()
        } else if raw.get("accessToken").is_some() || raw.get("access_token").is_some() {
            json!({ "auth": raw.clone(), "account": profile.clone() })
        } else {
            json!({ "auth": {}, "account": profile.clone() })
        };

        let mut account = json!({
            "id": self.id,
            "uid": uid,
            "nickname": self.nickname.clone().unwrap_or_default(),
            "variant": variant.as_str(),
            "access_token": strip_bearer(&self.access_token),
            "refresh_token": self
                .refresh_token
                .as_deref()
                .map(strip_bearer)
                .unwrap_or_default(),
            "token_type": token_type,
            "domain": domain,
            "profile_raw": profile,
            "auth_raw": auth_raw,
            "createdAt": wb_switch_core::modules::config::now_ms(),
        });
        if let Some(expires_at) = self.expires_at_ms() {
            account["expiresAt"] = json!(expires_at);
        }
        account
    }

    /// `expiresAt` 统一成毫秒；无法解析返回 `None`。
    pub fn expires_at_ms(&self) -> Option<i64> {
        parse_epoch_ms(self.expires_at.as_ref()?)
    }

    /// 对外展示用的 uid（掩码）。
    pub fn uid_masked(&self) -> String {
        let account = self.to_core_account();
        let uid = account.get("uid").and_then(Value::as_str).unwrap_or("");
        mask_uid(uid)
    }
}

/// 整个安装请求体。
#[derive(Debug, Deserialize)]
pub struct SwitchRequest {
    pub target: String,
    pub account: AccountPayload,
    #[serde(default)]
    pub options: SwitchOptions,
}

/// 校验后的切换输入（供 runner 使用）。
#[derive(Debug)]
pub struct SwitchInput {
    pub target: Target,
    pub account: AccountPayload,
    pub options: SwitchOptions,
}

impl SwitchInput {
    /// 从请求体构造并校验；`Err` 为 `(code, message)`，由调用方转成 `ApiError`。
    pub fn from_request(request: SwitchRequest) -> Result<Self, (String, String)> {
        let target = Target::parse(&request.target).ok_or_else(|| {
            (
                crate::error::code::INVALID_REQUEST.to_string(),
                format!(
                    "未知 target: {}（可选 workbuddy/ide/cli/vscode/jetbrains/all）",
                    request.target
                ),
            )
        })?;
        if !target.implemented() {
            return Err((
                crate::error::code::NOT_SUPPORTED.to_string(),
                format!(
                    "target={} 的切号在当前平台尚未实现（Windows 支持 workbuddy/ide/cli/vscode/jetbrains/all）",
                    target.as_str()
                ),
            ));
        }
        request
            .account
            .validate()
            .map_err(|message| (crate::error::code::INVALID_REQUEST.to_string(), message))?;
        Ok(Self {
            target,
            account: request.account,
            options: request.options,
        })
    }
}

/// uid 掩码：`u***1234`。空 uid 返回空串（不伪造）。
pub fn mask_uid(uid: &str) -> String {
    let trimmed = uid.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    let chars: Vec<char> = trimmed.chars().collect();
    if chars.len() <= 4 {
        return "***".to_string();
    }
    let tail: String = chars[chars.len() - 4..].iter().collect();
    format!("{}***{}", chars[0], tail)
}

/// 账号指纹：`sha256("{variant}:{uid}")` 的小写 hex。
///
/// **必须与主服务 `accounts.uid_hash` 逐字节一致**（`server/ofa/accounts/store.py` 的
/// `sha256(f'{variant}:{uid}')`），前端才能拿它把「客户端本地登录的 uid」匹配到账号卡。
/// 明文 uid 只在内存里参与哈希，绝不返回、绝不落日志。
pub fn uid_hash(variant: &str, uid: &str) -> String {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(format!("{variant}:{uid}").as_bytes());
    hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// 去掉 `Bearer ` 前缀（各客户端写回时不带前缀）。
pub fn strip_bearer(token: &str) -> &str {
    let trimmed = token.trim();
    trimmed.strip_prefix("Bearer ").unwrap_or(trimmed).trim()
}

fn first_text(value: &Value, keys: &[&str]) -> Option<String> {
    keys.iter().find_map(|key| {
        value
            .get(*key)
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|text| !text.is_empty())
            .map(str::to_string)
    })
}

/// 收集 `raw` 里的明文凭据（含加密信封内部字符串）。
fn collect_raw_secrets(value: &Value, out: &mut Vec<String>) {
    const SECRET_KEYS: [&str; 8] = [
        "accesstoken",
        "access_token",
        "refreshtoken",
        "refresh_token",
        "wrapped",
        "cipher",
        "ciphertext",
        "plaintext",
    ];
    match value {
        Value::Object(map) => {
            for (key, inner) in map {
                let lower = key.to_ascii_lowercase();
                if SECRET_KEYS.contains(&lower.as_str()) {
                    match inner {
                        Value::String(text) => out.push(text.trim().to_string()),
                        other => collect_strings(other, out),
                    }
                } else {
                    collect_raw_secrets(inner, out);
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                collect_raw_secrets(item, out);
            }
        }
        _ => {}
    }
}

fn collect_strings(value: &Value, out: &mut Vec<String>) {
    match value {
        Value::String(text) => out.push(text.trim().to_string()),
        Value::Array(items) => items.iter().for_each(|item| collect_strings(item, out)),
        Value::Object(map) => map.values().for_each(|item| collect_strings(item, out)),
        _ => {}
    }
}

/// 秒 / 毫秒 / RFC 3339 → 毫秒。
fn parse_epoch_ms(value: &Value) -> Option<i64> {
    let raw = match value {
        Value::Number(number) => number.as_i64().or_else(|| number.as_f64().map(|f| f as i64))?,
        Value::String(text) => {
            let trimmed = text.trim();
            if trimmed.is_empty() {
                return None;
            }
            match trimmed.parse::<i64>() {
                Ok(number) => number,
                Err(_) => chrono::DateTime::parse_from_rfc3339(trimmed)
                    .ok()
                    .map(|when| when.timestamp_millis())
                    .or_else(|| {
                        chrono::NaiveDateTime::parse_from_str(trimmed, "%Y-%m-%dT%H:%M:%S")
                            .ok()
                            .map(|when| when.and_utc().timestamp_millis())
                    })?,
            }
        }
        _ => return None,
    };
    // 与 core `config::norm_ts` 同口径：小于 1e10 视为秒。
    Some(if raw < 10_000_000_000 {
        raw.saturating_mul(1000)
    } else {
        raw
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn payload(value: Value) -> AccountPayload {
        serde_json::from_value(value).expect("payload should deserialize")
    }

    #[test]
    fn target_parsing_accepts_aliases_and_rejects_unknown() {
        assert_eq!(Target::parse("workbuddy"), Some(Target::Workbuddy));
        assert_eq!(Target::parse(" CodeBuddy_IDE "), Some(Target::Ide));
        assert_eq!(Target::parse("cli"), Some(Target::Cli));
        assert_eq!(Target::parse("vscode_ext"), Some(Target::Vscode));
        assert_eq!(Target::parse("ALL"), Some(Target::All));
        assert_eq!(Target::parse("nope"), None);
    }

    #[test]
    fn all_targets_are_implemented_on_windows() {
        assert!(Target::Workbuddy.implemented());
        for target in [
            Target::Ide,
            Target::Cli,
            Target::Vscode,
            Target::Jetbrains,
            Target::All,
        ] {
            assert_eq!(target.implemented(), cfg!(windows), "{}", target.as_str());
        }
    }

    #[test]
    fn all_fans_out_to_five_targets_in_order() {
        let targets = Target::All.sub_targets();
        let names: Vec<&str> = targets.iter().map(|target| target.as_str()).collect();
        assert_eq!(
            names,
            vec!["workbuddy", "ide", "cli", "vscode", "jetbrains"]
        );
        assert_eq!(Target::Ide.sub_targets(), vec![Target::Ide]);
    }

    #[test]
    fn core_account_is_built_from_raw_login_state() {
        let account = payload(json!({
            "id": "acc_1",
            "variant": "cn",
            "nickname": "Tester",
            "accessToken": "Bearer access-token-123",
            "refreshToken": "refresh-token-456",
            "expiresAt": 1_800_000_000_i64,
            "raw": {
                "account": {"uid": "uid-abcdef1234", "nickname": "Tester"},
                "auth": {"domain": "www.codebuddy.cn", "tokenType": "Bearer"}
            }
        }));
        let core = account.to_core_account();
        assert_eq!(core["uid"], "uid-abcdef1234");
        assert_eq!(core["access_token"], "access-token-123", "必须去掉 Bearer 前缀");
        assert_eq!(core["refresh_token"], "refresh-token-456");
        assert_eq!(core["domain"], "www.codebuddy.cn");
        assert_eq!(core["expiresAt"], 1_800_000_000_000_i64, "秒应换算成毫秒");
        assert_eq!(core["profile_raw"]["uid"], "uid-abcdef1234");
        assert_eq!(core["auth_raw"]["auth"]["domain"], "www.codebuddy.cn");
        assert_eq!(core["variant"], "cn");
    }

    #[test]
    fn raw_that_is_already_auth_object_is_wrapped() {
        let account = payload(json!({
            "id": "acc_2",
            "accessToken": "at-2",
            "raw": {"accessToken": "at-2", "domain": "www.workbuddy.ai"}
        }));
        let core = account.to_core_account();
        assert_eq!(core["auth_raw"]["auth"]["accessToken"], "at-2");
        assert_eq!(core["domain"], "www.workbuddy.ai");
        assert_eq!(core["variant"], "cn", "未给 variant 时回落国内版");
    }

    #[test]
    fn decimal_epoch_seconds_and_rfc3339_are_both_accepted() {
        let seconds = payload(json!({"id": "a", "accessToken": "t", "expiresAt": 1_800_000_000_i64}));
        assert_eq!(seconds.expires_at_ms(), Some(1_800_000_000_000));
        let text = payload(json!({
            "id": "a",
            "accessToken": "t",
            "expiresAt": "2030-01-01T00:00:00+08:00"
        }));
        // 2030-01-01T00:00:00+08:00 == 2029-12-31T16:00:00Z == 1893427200s
        assert_eq!(text.expires_at_ms(), Some(1_893_427_200_000));
        let none = payload(json!({"id": "a", "accessToken": "t"}));
        assert_eq!(none.expires_at_ms(), None);
    }

    #[test]
    fn validation_rejects_empty_credentials() {
        assert!(payload(json!({"id": "", "accessToken": "t"}))
            .validate()
            .is_err());
        assert!(payload(json!({"id": "a", "accessToken": "  "}))
            .validate()
            .is_err());
        assert!(payload(json!({"id": "a", "accessToken": "Bearer"}))
            .validate()
            .is_err());
        assert!(payload(json!({"id": "a", "accessToken": "t"}))
            .validate()
            .is_ok());
    }

    #[test]
    fn secrets_include_raw_tokens_but_not_short_strings() {
        let account = payload(json!({
            "id": "a",
            "accessToken": "access-token-value",
            "refreshToken": "refresh-token-value",
            "raw": {"auth": {"accessToken": "raw-access-token", "domain": "x"}}
        }));
        let secrets = account.secrets();
        assert!(secrets.contains(&"access-token-value".to_string()));
        assert!(secrets.contains(&"refresh-token-value".to_string()));
        assert!(secrets.contains(&"raw-access-token".to_string()));
        assert!(!secrets.iter().any(|item| item == "x"), "{secrets:?}");
    }

    #[test]
    fn uid_is_masked() {
        assert_eq!(mask_uid("uid-abcdef1234"), "u***1234");
        assert_eq!(mask_uid("abcd"), "***");
        assert_eq!(mask_uid(""), "");
    }

    #[test]
    fn target_validation_follows_platform_matrix() {
        let request = SwitchRequest {
            target: "ide".to_string(),
            account: payload(json!({"id": "a", "accessToken": "t"})),
            options: SwitchOptions::default(),
        };
        match SwitchInput::from_request(request) {
            Ok(input) => assert!(input.target.implemented(), "只有已实现的 target 才允许通过"),
            Err((code, _)) => {
                assert!(!Target::Ide.implemented());
                assert_eq!(code, crate::error::code::NOT_SUPPORTED);
            }
        }
    }

    #[test]
    fn unknown_target_is_invalid_request() {
        let request = SwitchRequest {
            target: "nope".to_string(),
            account: payload(json!({"id": "a", "accessToken": "t"})),
            options: SwitchOptions::default(),
        };
        let error = SwitchInput::from_request(request).unwrap_err();
        assert_eq!(error.0, crate::error::code::INVALID_REQUEST);
    }

    #[test]
    fn uid_hash_matches_the_main_service_formula() {
        // 固定向量：主服务 `uid_hash('cn', 'u-1')`。
        assert_eq!(
            uid_hash("cn", "u-1"),
            "bda1b7b1b0313f776efe1673a0ac26431c71550771a6c912949636fb2c7fca75"
        );
        assert_eq!(
            uid_hash("ai", "u-1"),
            "b3f1ac6f488c19c6494d8dff1bad9c7fc0481a76687be01982dd9428913801ef"
        );
        // variant 参与哈希：同一 uid 在两档下指纹不同。
        assert_ne!(uid_hash("cn", "u-1"), uid_hash("ai", "u-1"));
    }

    #[test]
    fn debug_never_prints_tokens() {
        let account = payload(json!({
            "id": "a",
            "accessToken": "super-secret-token",
            "refreshToken": "super-secret-refresh",
            "raw": {"auth": {"accessToken": "raw-secret-token"}}
        }));
        let text = format!("{account:?}");
        assert!(!text.contains("super-secret-token"), "{text}");
        assert!(!text.contains("super-secret-refresh"), "{text}");
        assert!(!text.contains("raw-secret-token"), "{text}");
    }
}
