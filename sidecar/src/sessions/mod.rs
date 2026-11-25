//! 会话枚举与复制（第一片：WorkBuddy 桌面端 + CodeBuddy IDE）。
//!
//! # 存储格式结论（来自 wb-switch-core 的只读调研）
//!
//! ## WorkBuddy 桌面端（`<档位数据根>` = `~/.workbuddy{,-ai}`）
//!
//! 三件套，缺一不可：
//! 1. 元数据：`workbuddy.db` 的 `sessions` 表。列含
//!    `id`（会话 id，带连字符 UUID）、`user_id`（归属账号 uid）、`cwd`、`title`、
//!    `custom_title`、`created_at`、`updated_at`、`deleted_at`、`is_playground`，
//!    旧版客户端可能缺 `custom_title` / `is_playground`（**必须按列存在性降级**）。
//! 2. 正文：`projects/<工作区目录>/<会话 id>.jsonl`，每行一条消息，行内含 `sessionId`
//!    （有的版本写在每行、有的只在部分行）；目录名由客户端按 `cwd` 推导，复制时沿用源目录名。
//! 3. 云端映射：`edge-sync-mapping-v{N}.db`。**本工具不写**——上游实测预写会让客户端
//!    判定「已迁移」而跳过上传，映射行由客户端的 edge-sync 扩展在下次启动迁移时自行写入。
//!
//! 归属判定只看 `sessions.user_id`（未删除）；正文里没有账号信息。
//!
//! ## CodeBuddy IDE（`<数据根>` = `%LOCALAPPDATA%\CodeBuddyExtension\Data`）
//!
//! 国内版与国际版**共用同一棵会话树**：
//!
//! ```text
//! <数据根>/<uid>/CodeBuddyIDE/<uid>/history/<工作区hash(md5 32hex)>/
//!     index.json                      # {"conversations":[{id,name,type,createdAt,lastMessageAt}],"current":id}
//!     <会话 id(32hex)>/
//!         index.json                  # {"messages":[{id,type,role,isComplete}],"requests":[...]}
//!         messages/<消息 id>.json      # {"role","message":"<字符串化 JSON>","id","extra":"<字符串化 JSON>","createdAt"}
//! ```
//!
//! 归属判定只看路径里的 `<uid>` 段；会话 id 是 32 位小写 hex（不是 UUID）。
//!
//! # 本片实现边界
//!
//! - 只读枚举/详情**不解密 token**：WorkBuddy 的 uid 直接取 `account.uid`（主服务传入）或
//!   登录态文件里的 `account.uid`；IDE 的 uid 由主服务传入（解密 secret 读 uid 属于切号侧的事）。
//! - 复制不改源会话；目标 id 用**确定性派生**（同一 源会话→目标账号 恒定），因此天然幂等，
//!   并且不需要任何额外持久化（关联关系由主服务存）。
//! - 写入一律「临时文件/目录 + rename」，失败先回滚本条的索引与文件，不留半个会话；
//!   目标将被覆盖的内容先进**内存**还原点（不写 `~/.wb-switch`、不写客户端外的目录）。
//! - 不碰 `~/.wb-switch`：不写关联表/基线/操作日志/备份目录。

pub mod history;
pub mod sync;
pub mod workbuddy;

use std::path::PathBuf;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use wb_switch_core::modules::variant::WbVariant;
use wb_switch_core::modules::vscode_session::{CODEBUDDY_IDE_STORE, VSCODE_STORE};

use crate::logging;
use crate::switch::RunError;

/// 会话复制任务类型（`Job.type`）。
pub const JOB_KIND_COPY: &str = "session.copy";

/// 支持的客户端（本片：WorkBuddy 桌面端 + CodeBuddy IDE）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Client {
    Workbuddy,
    Ide,
    Vscode,
}

impl Client {
    pub fn parse(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "workbuddy" | "wb" | "desktop" => Some(Self::Workbuddy),
            "ide" | "codebuddy_ide" | "codebuddy-ide" => Some(Self::Ide),
            "vscode" | "vscode_ext" | "vscode-ext" => Some(Self::Vscode),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Workbuddy => "workbuddy",
            Self::Ide => "ide",
            Self::Vscode => "vscode",
        }
    }

    /// 该客户端的会话存储描述符（history 树类客户端才有；WorkBuddy 用 SQLite + JSONL）。
    pub(crate) fn store_spec(self) -> Option<wb_switch_core::modules::vscode_session::SessionStoreSpec> {
        match self {
            Self::Ide => Some(CODEBUDDY_IDE_STORE),
            Self::Vscode => Some(VSCODE_STORE),
            Self::Workbuddy => None,
        }
    }

    /// 是否支持会话读取/复制。
    ///
    /// 三端都是「文件 + SQLite」操作，不需要 Safe Storage，因此跨平台可用
    /// （与「切号」不同——切号写加密登录态，只在 Windows 实现）。
    pub fn supported(self) -> bool {
        true
    }
}

/// 客户端账号身份（sidecar 没有账号库，由主服务随请求提供）。
#[derive(Debug, Clone, Deserialize)]
pub struct AccountRef {
    /// OFA 账号 id（原样回显，sidecar 不解释）。
    pub id: String,
    /// 客户端侧 uid（WorkBuddy `sessions.user_id` / IDE 路径段）。缺省时可从客户端登录态推断。
    #[serde(default)]
    pub uid: Option<String>,
    /// 档位 `cn|ai`（只影响 WorkBuddy 数据根；IDE 两档共用一个数据根）。
    #[serde(default)]
    pub variant: Option<String>,
}

impl AccountRef {
    pub fn variant(&self) -> WbVariant {
        WbVariant::parse(self.variant.as_deref())
    }

    pub fn uid(&self) -> Option<String> {
        self.uid
            .as_deref()
            .map(str::trim)
            .filter(|uid| !uid.is_empty())
            .map(str::to_string)
    }
}

/// 会话摘要（`GET /sessions` 的条目）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionSummary {
    pub id: String,
    pub title: String,
    /// epoch 毫秒。
    pub updated_at: i64,
    pub message_count: u64,
    pub bytes: u64,
    /// 工作区标识（WorkBuddy 是 `projects/` 下的目录名；IDE 是工作区 hash）。缺失为 `null`。
    pub workspace: Option<String>,
}

/// 会话详情（`GET /sessions/{client}/{id}`）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionDetail {
    pub id: String,
    pub title: String,
    pub updated_at: i64,
    pub message_count: u64,
    pub bytes: u64,
    pub workspace: Option<String>,
    /// 首条用户消息摘要（截断到 200 字符）；没有则为 `null`。
    pub first_user_message: Option<String>,
}

/// 单个会话的复制结果。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CopyItemResult {
    pub source_id: String,
    pub new_id: String,
    /// `copied` / `already` / `error`
    pub status: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<Value>,
    /// 该副本的工作区标识（IDE 用于回填关联建议）。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub workspace: Option<String>,
    /// 写入前是否存在需要还原的同名内容（内存还原点命中）。
    pub had_existing_target: bool,
}

/// 一次复制的输入。
#[derive(Debug, Clone)]
pub struct CopyRequest {
    pub client: Client,
    pub from: AccountRef,
    pub to: AccountRef,
    pub session_ids: Vec<String>,
    pub restart: bool,
    /// 数据根覆盖（测试沙箱 / 非标准安装）；空 = 按客户端默认解析。
    pub roots: Vec<PathBuf>,
}

impl CopyRequest {
    /// 源账号与目标账号必须不同，否则复制没有意义（也会污染目标工作区索引）。
    pub fn validate(&self) -> Result<(), RunError> {
        if !self.client.supported() {
            return Err(RunError::not_supported(format!(
                "client={} 的会话复制在当前平台未实现",
                self.client.as_str()
            )));
        }
        if self.session_ids.is_empty() {
            return Err(RunError::invalid_request("sessionIds 不能为空"));
        }
        for session_id in &self.session_ids {
            crate::security::validate_session_id(session_id)
                .map_err(|error| RunError::new(error.code, error.message))?;
        }
        let from_uid = self
            .from
            .uid()
            .ok_or_else(|| RunError::invalid_request("fromAccount 缺少 uid（客户端侧账号标识）"))?;
        let to_uid = self
            .to
            .uid()
            .ok_or_else(|| RunError::invalid_request("toAccount 缺少 uid（客户端侧账号标识）"))?;
        if from_uid == to_uid {
            return Err(RunError::invalid_request(
                "源账号与目标账号的 uid 相同，无需复制会话",
            ));
        }
        if self.from.id.trim().is_empty() || self.to.id.trim().is_empty() {
            return Err(RunError::invalid_request(
                "fromAccountId / toAccountId 不能为空",
            ));
        }
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// 数据根解析
// ---------------------------------------------------------------------------

/// 解析源/目标数据根。
///
/// - `roots` 为空时按客户端默认：WorkBuddy 取档位数据根（`~/.workbuddy{,-ai}`），
///   IDE 取 `%LOCALAPPDATA%\CodeBuddyExtension\Data`；
/// - `roots` 非空时：WorkBuddy 用第一个（源/目标同根，跨档由 variant 决定默认值），
///   IDE 用第一个（两档共用一棵树）。
pub fn resolve_roots(client: Client, roots: &[PathBuf], variant: WbVariant) -> Result<Vec<PathBuf>, RunError> {
    if !roots.is_empty() {
        return Ok(roots.to_vec());
    }
    match client {
        Client::Workbuddy => Ok(vec![variant.data_root()]),
        other => {
            let spec = other.store_spec().expect("history 客户端必有 spec");
            history::default_root(spec)
                .map(|root| vec![root])
                .ok_or_else(|| {
                    RunError::client_not_installed(format!(
                        r"未找到 {} 会话数据目录（%LOCALAPPDATA%\CodeBuddyExtension\Data）",
                        other.as_str()
                    ))
                })
        }
    }
}

/// 可注入的会话复制执行器（生产用 [`RealCopyRunner`]；测试注入假实现）。
pub trait CopyRunner: Send + Sync {
    fn name(&self) -> &'static str;
    fn run(&self, request: &CopyRequest, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError>;
}

/// 真实执行器。
#[derive(Debug, Default, Clone, Copy)]
pub struct RealCopyRunner;

impl CopyRunner for RealCopyRunner {
    fn name(&self) -> &'static str {
        "core"
    }

    fn run(&self, request: &CopyRequest, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        copy(request, progress)
    }
}

/// 会话列表（`GET /sessions`）。
pub fn list(
    client: Client,
    account: &AccountRef,
    roots: &[PathBuf],
) -> Result<Value, RunError> {
    if !client.supported() {
        return Err(RunError::not_supported(format!(
            "client={} 的会话读取在当前平台未实现",
            client.as_str()
        )));
    }
    let uid = account.uid();
    let roots = resolve_roots(client, roots, account.variant())?;
    let mut sessions: Vec<SessionSummary> = Vec::new();
    let mut skipped = 0usize;
    let mut resolved_uid = uid.clone();

    match client {
        Client::Workbuddy => {
            for root in &roots {
                // 未显式给 uid 时，从该档位登录态文件里读 `account.uid`（不解密任何 token）。
                let effective_uid = match uid.clone() {
                    Some(uid) => Some(uid),
                    None => workbuddy::uid_from_auth_file(root),
                };
                let Some(effective_uid) = effective_uid else {
                    continue;
                };
                resolved_uid = Some(effective_uid.clone());
                sessions.extend(workbuddy::list(root, &effective_uid)?);
            }
        }
        Client::Ide | Client::Vscode => {
            let spec = client.store_spec().expect("history 客户端必有 spec");
            let uid = uid.ok_or_else(|| {
                RunError::invalid_request(format!(
                    "client={} 需要 uid（客户端侧账号标识）：sidecar 不解密客户端登录凭据",
                    client.as_str()
                ))
            })?;
            for root in &roots {
                let (items, bad) = history::list(spec, root, &uid)?;
                sessions.extend(items);
                skipped += bad;
            }
        }
    }

    sessions.sort_by(|left, right| right.updated_at.cmp(&left.updated_at));
    let mut payload = json!({
        "sessions": sessions,
        "source": {
            "client": client.as_str(),
            "accountId": account.id,
            "uid": resolved_uid,
            "variant": account.variant().as_str(),
            "roots": roots.iter().map(|root| root.to_string_lossy().to_string()).collect::<Vec<_>>(),
        },
    });
    if skipped > 0 {
        // 索引损坏的工作区数量：宁可少报，也不把坏数据当空会话。
        payload["skipped"] = json!(skipped);
    }
    logging::info(&format!(
        "sessions.list client={} account={} count={}",
        client.as_str(),
        account.id,
        sessions.len()
    ));
    Ok(payload)
}

/// 会话详情（`GET /sessions/{client}/{id}`）。
pub fn detail(
    client: Client,
    account: &AccountRef,
    session_id: &str,
    roots: &[PathBuf],
) -> Result<Value, RunError> {
    if !client.supported() {
        return Err(RunError::not_supported(format!(
            "client={} 的会话读取在当前平台未实现",
            client.as_str()
        )));
    }
    let session_id = crate::security::validate_session_id(session_id)
        .map_err(|error| RunError::new(error.code, error.message))?;
    let uid = account.uid();
    let roots = resolve_roots(client, roots, account.variant())?;
    let mut last_error: Option<RunError> = None;

    for root in &roots {
        let outcome = match client {
            Client::Workbuddy => match uid.clone().or_else(|| workbuddy::uid_from_auth_file(root)) {
                Some(effective_uid) => workbuddy::detail(root, &effective_uid, session_id),
                None => Err(crate::sessions::LookupError::NoAccount),
            },
            Client::Ide | Client::Vscode => {
                let spec = client.store_spec().expect("history 客户端必有 spec");
                match &uid {
                    Some(effective_uid) => {
                        history::detail(spec, root, effective_uid, session_id)
                    }
                    None => Err(crate::sessions::LookupError::NoAccount),
                }
            }
        };
        match outcome {
            Ok(found) => {
                let mut payload = serde_json::to_value(found).map_err(|error| {
                    RunError::internal(format!("会话详情序列化失败：{error}"))
                })?;
                payload["source"] = json!({
                    "client": client.as_str(),
                    "accountId": account.id,
                    "uid": uid,
                    "variant": account.variant().as_str(),
                    "roots": roots.iter().map(|root| root.to_string_lossy().to_string()).collect::<Vec<_>>(),
                });
                return Ok(payload);
            }
            Err(LookupError::NotFound) => continue,
            Err(LookupError::NoAccount) => {
                last_error = Some(RunError::invalid_request(
                    "缺少 uid 或客户端登录态：无法定位该账号的会话",
                ));
            }
            Err(LookupError::Failed(message)) => {
                last_error = Some(RunError::client_state_error(message));
            }
        }
    }

    Err(last_error.unwrap_or_else(|| {
        RunError::new(
            crate::error::code::SESSION_NOT_FOUND,
            format!("会话不存在: {session_id}"),
        )
    }))
}

/// 查找失败的三态（「这棵树里没有」与「数据坏了」必须区分）。
#[derive(Debug)]
pub enum LookupError {
    NotFound,
    NoAccount,
    Failed(String),
}

impl LookupError {
    pub fn failed(message: impl Into<String>) -> Self {
        Self::Failed(message.into())
    }
}

/// 执行一次会话复制（Job 执行体）。返回 `{copies, linkSuggestion, ...}`。
pub fn copy(request: &CopyRequest, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    request.validate()?;
    let Some(source_uid) = request.from.uid() else {
        return Err(RunError::invalid_request(
            "fromAccount 缺少 uid（客户端侧账号标识）",
        ));
    };
    let Some(target_uid) = request.to.uid() else {
        return Err(RunError::invalid_request(
            "toAccount 缺少 uid（客户端侧账号标识）",
        ));
    };

    // 源/目标数据根：
    // - 未给 roots：WorkBuddy 各按自己档位的数据根（支持跨档复制），IDE 用默认数据根；
    // - roots 一条：两侧同根（常规沙箱）；
    // - roots 两条：`[源, 目标]`（跨档沙箱）。
    let (source_root, target_root) = match request.roots.len() {
        0 => (
            resolve_roots(request.client, &[], request.from.variant())?
                .into_iter()
                .next()
                .ok_or_else(|| RunError::client_not_installed("无法定位源账号会话数据根"))?,
            resolve_roots(request.client, &[], request.to.variant())?
                .into_iter()
                .next()
                .ok_or_else(|| RunError::client_not_installed("无法定位目标账号会话数据根"))?,
        ),
        1 => (request.roots[0].clone(), request.roots[0].clone()),
        _ => (request.roots[0].clone(), request.roots[1].clone()),
    };

    progress(10, "正在校验源会话…");
    let mut copies: Vec<CopyItemResult> = Vec::new();
    let total = request.session_ids.len();

    for (index, session_id) in request.session_ids.iter().enumerate() {
        let percent = 10 + ((index as u32) * 80) / total.max(1) as u32;
        progress(
            percent,
            &format!("正在复制会话 {}/{total}…", index + 1),
        );
        let outcome = match request.client {
            Client::Workbuddy => workbuddy::copy_one(
                &source_root,
                &target_root,
                &source_uid,
                &target_uid,
                session_id.trim(),
            ),
            Client::Ide | Client::Vscode => history::copy_one(
                request.client.store_spec().expect("history 客户端必有 spec"),
                request.client,
                &source_root,
                &target_root,
                &source_uid,
                &target_uid,
                session_id.trim(),
            ),
        };
        match outcome {
            Ok(item) => copies.push(item),
            Err(error) => copies.push(CopyItemResult {
                source_id: session_id.trim().to_string(),
                new_id: String::new(),
                status: "error",
                error: Some(error),
                workspace: None,
                had_existing_target: false,
            }),
        }
    }

    progress(95, "正在汇总复制结果…");
    let link_suggestion = link_suggestion(request, &copies, &target_uid);
    let ok_count = copies.iter().filter(|item| item.status != "error").count();
    let error_count = copies.len() - ok_count;

    Ok(json!({
        "ok": error_count == 0,
        "client": request.client.as_str(),
        "fromAccountId": request.from.id,
        "toAccountId": request.to.id,
        "copiedCount": ok_count,
        "errorCount": error_count,
        "copies": copies,
        // 关联建议：只回给主服务落库，sidecar 不持久化。
        "linkSuggestion": link_suggestion,
    }))
}

/// 组装关联建议：只包含真正落地的副本（`already` 也算落地，主服务可据此补登关联）。
fn link_suggestion(request: &CopyRequest, copies: &[CopyItemResult], _target_uid: &str) -> Value {
    let now = logging::now_iso();
    let entries: Vec<Value> = copies
        .iter()
        .filter(|item| item.status == "copied" || item.status == "already")
        .map(|item| {
            json!({
                "accountId": request.to.id,
                "sessionId": item.new_id,
                "updatedAt": now,
            })
        })
        .collect();
    json!({
        "client": request.client.as_str(),
        "sourceAccountId": request.from.id,
        "copies": entries,
    })
}

// ---------------------------------------------------------------------------
// 确定性 id（幂等的唯一实现点）
// ---------------------------------------------------------------------------

/// 由「客户端 + 源会话 + 目标账号」派生新 id。
///
/// 用 UUID v5（名字空间 + 名字的 SHA-1）：同一组输入恒得同一 id，
/// 因此重放同一请求时目标侧已存在的副本会被识别为 `already`，
/// 不需要任何本地/远端持久化（这是「不持久化 link」前提下的幂等实现）。
pub fn derived_id(client: Client, workspace: Option<&str>, source_id: &str, target_uid: &str) -> uuid::Uuid {
    let name = match workspace {
        Some(workspace) => format!(
            "ofa-session-copy:{}:{workspace}:{source_id}:{target_uid}",
            client.as_str()
        ),
        None => format!(
            "ofa-session-copy:{}:{source_id}:{target_uid}",
            client.as_str()
        ),
    };
    uuid::Uuid::new_v5(&uuid::Uuid::NAMESPACE_URL, name.as_bytes())
}

/// 截断到 `limit` 个字符（按字符，不按字节，避免切坏中文）。
pub(crate) fn truncate_chars(text: &str, limit: usize) -> String {
    let trimmed = text.trim();
    if trimmed.chars().count() <= limit {
        return trimmed.to_string();
    }
    let mut out: String = trimmed.chars().take(limit).collect();
    out.push('…');
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn client_parsing_accepts_aliases() {
        assert_eq!(Client::parse("workbuddy"), Some(Client::Workbuddy));
        assert_eq!(Client::parse(" IDE "), Some(Client::Ide));
        assert_eq!(Client::parse("vscode"), Some(Client::Vscode));
        assert_eq!(Client::parse("jetbrains"), None);
    }

    #[test]
    fn derived_id_is_stable_and_account_scoped() {
        let first = derived_id(Client::Workbuddy, None, "sess-1", "uid-b");
        let again = derived_id(Client::Workbuddy, None, "sess-1", "uid-b");
        let other_target = derived_id(Client::Workbuddy, None, "sess-1", "uid-c");
        let other_source = derived_id(Client::Workbuddy, None, "sess-2", "uid-b");
        assert_eq!(first, again, "同输入必须得到同 id（幂等的基础）");
        assert_ne!(first, other_target);
        assert_ne!(first, other_source);
        assert_ne!(first, uuid::Uuid::from_u128(0));
        // WorkBuddy 会话 id 是带连字符 UUID。
        assert_eq!(first.to_string().len(), 36);
    }

    #[test]
    fn ide_derived_id_is_32_hex_and_workspace_scoped() {
        let id = derived_id(Client::Ide, Some("ws1"), "conv", "uid-b")
            .simple()
            .to_string();
        assert_eq!(id.len(), 32);
        assert!(id.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte)));
        assert_ne!(
            id,
            derived_id(Client::Ide, Some("ws2"), "conv", "uid-b")
                .simple()
                .to_string(),
            "不同工作区不能撞 id"
        );
    }

    #[test]
    fn copy_request_validation_rejects_bad_inputs() {
        let base = CopyRequest {
            client: Client::Workbuddy,
            from: AccountRef {
                id: "a".into(),
                uid: Some("uid-a".into()),
                variant: Some("cn".into()),
            },
            to: AccountRef {
                id: "b".into(),
                uid: Some("uid-b".into()),
                variant: Some("cn".into()),
            },
            session_ids: vec!["s1".into()],
            restart: false,
            roots: Vec::new(),
        };
        assert!(base.validate().is_ok());

        let mut same_uid = base.clone();
        same_uid.to.uid = Some("uid-a".into());
        assert!(same_uid.validate().is_err());

        let mut no_uid = base.clone();
        no_uid.to.uid = None;
        assert!(no_uid.validate().is_err());

        let mut empty = base.clone();
        empty.session_ids.clear();
        assert!(empty.validate().is_err());
    }

    #[test]
    fn truncate_keeps_chinese_intact() {
        assert_eq!(truncate_chars("你好世界", 2), "你好…");
        assert_eq!(truncate_chars("hi", 5), "hi");
    }
}
