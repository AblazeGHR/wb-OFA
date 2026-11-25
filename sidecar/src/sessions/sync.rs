//! 会话关联同步原语（第一片：保守的 append / overwrite）。
//!
//! # 语义（对齐上游 `session_link::decide_sync` 的判定顺序）
//!
//! 「消息序列」按客户端取：
//! - WorkBuddy：JSONL 每条非空行 = 一条消息；
//! - CodeBuddy IDE / VS Code 插件：会话 `index.json` 的 `messages[]`，每条按其消息文件内容取摘要。
//!
//! 逐条摘要用 SHA-256（跨进程、跨版本稳定；`baselineHash` 要跨重启复用）。
//!
//! 判定顺序：
//! 1. 两边序列完全一致 → `noop`；
//! 2. 目标是源的**严格有序前缀** → `appended`（只追加缺失消息，零覆盖，不依赖基线）；
//! 3. 源是目标的严格有序前缀（目标已完整包含源）→ `noop` + `targetAhead: true`（无写入）；
//! 4. 有可用基线：
//!    - 基线 == 源摘要 → 只有目标新增 → `noop` + `targetAhead`；
//!    - 基线 == 目标摘要 → 目标自基线未动、源被改写/回滚 → 分歧 → `conflict`（除非覆盖）；
//!    - 基线两者都不匹配 → `baselineStale: true`，按第 5 步保守处理；
//! 5. 其余（双方都有改动 / 顺序重排 / 内容重写）→ `overwrite=false` 返回 `conflict`
//!    （带首个分歧位置与两边消息数），`overwrite=true` 用源覆盖目标。
//!
//! **baselineHash 缺失时的保守行为**：只认第 2、3 步这种「纯前缀关系」，其余一律 `conflict`——
//! 不猜测、不部分合并、不静默覆盖。基线只是额外的一道闸（能识别「目标自上次同步后被动过」），
//! 缺失不会让写入变得激进。
//!
//! # 写入保证
//!
//! - 源会话只读（`read` 阶段不做任何写入）；
//! - 追加：按顺序补消息文件/JSONL 行，最后**一次性**用临时文件 + rename 提交索引/正文；
//! - 覆盖：先写 `.tmp-<id>` 目录（或临时正文文件），再把旧目录/旧正文挪成 `.bak-`，
//!   提交失败按备份还原，成功后清理备份；
//! - 失败回滚到操作前状态，不留半个会话；
//! - 不写 `~/.wb-switch`：基线/关联由主服务存，本模块只回 `newBaselineHash`。

use std::path::PathBuf;

use serde_json::{json, Value};

use crate::logging;
use crate::sessions::workbuddy;
use crate::sessions::{history, Client, LookupError};
use crate::switch::RunError;

/// 链接里的一条副本（主服务落库的 `copies[]` 项）。
#[derive(Debug, Clone, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LinkCopy {
    pub account_id: String,
    pub session_id: String,
    #[serde(default)]
    pub updated_at: Option<String>,
    /// 上次同步后记录的副本内容摘要；缺失时走保守路径。
    #[serde(default)]
    pub baseline_hash: Option<String>,
}

/// 主服务持有的关联关系。
#[derive(Debug, Clone, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SessionLink {
    pub source_account_id: String,
    pub source_session_id: String,
    #[serde(default)]
    pub copies: Vec<LinkCopy>,
}

/// 一次同步请求。
#[derive(Debug, Clone)]
pub struct SyncRequest {
    pub client: Client,
    pub link: SessionLink,
    pub target_account_id: String,
    pub overwrite: bool,
    pub source: super::AccountRef,
    pub target: super::AccountRef,
    pub roots: Vec<PathBuf>,
}

impl SyncRequest {
    /// 找到目标账号在 link 里的副本条目（同步必须知道「目标侧是哪个会话」）。
    pub fn target_copy(&self) -> Option<&LinkCopy> {
        self.link
            .copies
            .iter()
            .find(|copy| copy.account_id == self.target_account_id)
    }

    pub fn validate(&self) -> Result<(), RunError> {
        if !self.client.supported() {
            return Err(RunError::not_supported(format!(
                "client={} 的会话同步在当前平台未实现",
                self.client.as_str()
            )));
        }
        crate::security::validate_session_id(&self.link.source_session_id)
            .map_err(|error| RunError::new(error.code, error.message))?;
        for copy in &self.link.copies {
            crate::security::validate_session_id(&copy.session_id)
                .map_err(|error| RunError::new(error.code, error.message))?;
        }
        if self.target_account_id.trim().is_empty() {
            return Err(RunError::invalid_request("targetAccountId 不能为空"));
        }
        if self.source.uid().is_none() || self.target.uid().is_none() {
            return Err(RunError::invalid_request(
                "sourceAccount / targetAccount 需要 uid（客户端侧账号标识）",
            ));
        }
        if self.target_copy().is_none() {
            return Err(RunError::invalid_request(format!(
                "link.copies 中没有目标账号 {} 的副本",
                self.target_account_id
            )));
        }
        Ok(())
    }
}

/// 判定结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Decision {
    /// 无需写入。
    Noop {
        /// 目标已完整包含源（源侧没有新内容）。
        target_ahead: bool,
    },
    /// 目标是源的严格前缀：从第 `from` 条开始追加。
    Append { from: usize },
    /// 用源覆盖目标。
    Overwrite,
    /// 分歧且未授权覆盖。
    Conflict { index: usize },
}

/// 判定输入。
pub struct DecisionInput<'a> {
    pub source: &'a [String],
    pub target: &'a [String],
    pub source_hash: &'a str,
    pub target_hash: &'a str,
    pub baseline_hash: Option<&'a str>,
    pub overwrite: bool,
}

/// 判定输出（附带基线诊断信息）。
pub struct DecisionOutcome {
    pub decision: Decision,
    pub baseline_stale: bool,
}

/// 纯函数：只吃摘要序列，不读不写文件。
pub fn decide(input: &DecisionInput<'_>) -> DecisionOutcome {
    let (source, target) = (input.source, input.target);
    if source == target {
        return DecisionOutcome {
            decision: Decision::Noop { target_ahead: false },
            baseline_stale: false,
        };
    }
    if is_prefix(target, source) {
        return DecisionOutcome {
            decision: Decision::Append { from: target.len() },
            baseline_stale: false,
        };
    }
    if is_prefix(source, target) {
        // 目标已完整包含源：没有可写内容。
        return DecisionOutcome {
            decision: Decision::Noop { target_ahead: true },
            baseline_stale: false,
        };
    }

    let mut baseline_stale = false;
    if let Some(baseline) = input.baseline_hash {
        let baseline_matches_source = baseline == input.source_hash;
        let baseline_matches_target = baseline == input.target_hash;
        if baseline_matches_source {
            // 源自基线未变、目标有新内容 → 只有目标新增。
            return DecisionOutcome {
                decision: Decision::Noop { target_ahead: true },
                baseline_stale: false,
            };
        }
        if baseline_matches_target {
            // 目标自基线未变、源被改写/回滚 → 属于分歧（需要显式覆盖）。
            return DecisionOutcome {
                decision: if input.overwrite {
                    Decision::Overwrite
                } else {
                    Decision::Conflict {
                        index: common_prefix_len(source, target),
                    }
                },
                baseline_stale: false,
            };
        }
        baseline_stale = true;
    }

    DecisionOutcome {
        decision: if input.overwrite {
            Decision::Overwrite
        } else {
            Decision::Conflict {
                index: common_prefix_len(source, target),
            }
        },
        baseline_stale,
    }
}

fn is_prefix(prefix: &[String], full: &[String]) -> bool {
    prefix.len() <= full.len() && full[..prefix.len()] == *prefix
}

fn common_prefix_len(left: &[String], right: &[String]) -> usize {
    let mut index = 0;
    while index < left.len() && index < right.len() && left[index] == right[index] {
        index += 1;
    }
    index
}

/// 稳定摘要：SHA-256 小写 hex（跨进程/跨版本可用作持久化基线）。
pub fn sha256_hex(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// 序列整体摘要（= `baselineHash`）：客户端名 + 条数 + 逐条摘要，避免跨客户端/跨条数撞值。
pub fn sequence_hash(client: Client, digests: &[String]) -> String {
    let mut canonical = format!("ofa-sync-v1:{}:{}", client.as_str(), digests.len());
    for digest in digests {
        canonical.push(':');
        canonical.push_str(digest);
    }
    sha256_hex(canonical.as_bytes())
}

/// 同步入口。
pub fn sync(request: &SyncRequest) -> Result<Value, RunError> {
    request.validate()?;
    // 目标与源是同一个账号 → 无事可做（也不允许自己覆盖自己）。
    if request.target_account_id == request.link.source_account_id {
        return Ok(noop_payload(request, "目标账号与源账号相同", false));
    }
    let source_uid = request.source.uid().expect("validate 已保证");
    let target_uid = request.target.uid().expect("validate 已保证");
    let target_copy = request
        .target_copy()
        .expect("validate 已保证")
        .session_id
        .trim()
        .to_string();
    let source_session = request.link.source_session_id.trim().to_string();
    if target_copy == source_session && source_uid == target_uid {
        return Ok(noop_payload(request, "目标会话与源会话相同", false));
    }

    let (source_root, target_root) = resolve_roots(request)?;

    let outcome = match request.client {
        Client::Workbuddy => workbuddy::sync_one(
            &source_root,
            &target_root,
            &source_uid,
            &target_uid,
            &source_session,
            &target_copy,
            request.target_copy().and_then(|copy| copy.baseline_hash.as_deref()),
            request.overwrite,
        ),
        Client::Ide | Client::Vscode => history::sync_one(
            request.client.store_spec().expect("history 客户端必有 spec"),
            request.client,
            &source_root,
            &target_root,
            &source_uid,
            &target_uid,
            &source_session,
            &target_copy,
            request.target_copy().and_then(|copy| copy.baseline_hash.as_deref()),
            request.overwrite,
        ),
    }
    .map_err(|error| match error {
        SyncError::Lookup(LookupError::NotFound) => RunError::new(
            crate::error::code::SESSION_NOT_FOUND,
            format!("会话不存在: {source_session} / {target_copy}"),
        ),
        SyncError::Lookup(LookupError::NoAccount) => {
            RunError::invalid_request("缺少 uid 或客户端登录态：无法定位该账号的会话")
        }
        SyncError::Lookup(LookupError::Failed(message)) => RunError::client_state_error(message),
        SyncError::Failed(message) => RunError::client_state_error(message),
        SyncError::Io(message) => RunError::io_error(message),
    })?;

    logging::info(&format!(
        "sessions.sync client={} status={} appended={} overwritten={}",
        request.client.as_str(),
        outcome.status,
        outcome.appended,
        outcome.overwritten
    ));

    let mut payload = outcome.into_json();
    payload["client"] = json!(request.client.as_str());
    payload["sourceAccountId"] = json!(request.link.source_account_id);
    payload["targetAccountId"] = json!(request.target_account_id);
    payload["sourceSessionId"] = json!(source_session);
    payload["targetSessionId"] = json!(target_copy);
    Ok(payload)
}

fn resolve_roots(request: &SyncRequest) -> Result<(PathBuf, PathBuf), RunError> {
    let missing = || RunError::client_not_installed("无法定位会话数据根");
    match request.roots.len() {
        0 => {
            let source = super::resolve_roots(request.client, &[], request.source.variant())?
                .into_iter()
                .next()
                .ok_or_else(missing)?;
            let target = super::resolve_roots(request.client, &[], request.target.variant())?
                .into_iter()
                .next()
                .ok_or_else(missing)?;
            Ok((source, target))
        }
        1 => Ok((request.roots[0].clone(), request.roots[0].clone())),
        _ => Ok((request.roots[0].clone(), request.roots[1].clone())),
    }
}

fn noop_payload(request: &SyncRequest, reason: &str, target_ahead: bool) -> Value {
    json!({
        "status": "noop",
        "appended": 0,
        "overwritten": false,
        "newUpdatedAt": logging::now_iso(),
        "newBaselineHash": Value::Null,
        "client": request.client.as_str(),
        "sourceAccountId": request.link.source_account_id,
        "targetAccountId": request.target_account_id,
        "sourceSessionId": request.link.source_session_id,
        "targetSessionId": request
            .target_copy()
            .map(|copy| copy.session_id.clone())
            .unwrap_or_default(),
        "targetAhead": target_ahead,
        "reason": reason,
    })
}

/// 同步过程中的内部错误（区分「找不到」「数据坏了」「IO 失败」）。
#[derive(Debug)]
pub enum SyncError {
    Lookup(LookupError),
    Failed(String),
    Io(String),
}

impl SyncError {
    pub fn failed(message: impl Into<String>) -> Self {
        Self::Failed(message.into())
    }

    pub fn io(message: impl Into<String>) -> Self {
        Self::Io(message.into())
    }
}

/// 一次同步的执行结果（各客户端适配器产出，统一序列化）。
#[derive(Debug)]
pub struct SyncOutcome {
    pub status: &'static str,
    pub appended: usize,
    pub overwritten: bool,
    pub conflict: Option<Value>,
    pub new_updated_at: String,
    pub new_baseline_hash: String,
    pub target_ahead: bool,
    pub baseline_stale: bool,
    pub baseline_missing: bool,
    pub source_message_count: usize,
    pub target_message_count: usize,
}

impl SyncOutcome {
    fn into_json(self) -> Value {
        let mut payload = json!({
            "status": self.status,
            "appended": self.appended,
            "overwritten": self.overwritten,
            "newUpdatedAt": self.new_updated_at,
            "newBaselineHash": self.new_baseline_hash,
            "targetAhead": self.target_ahead,
            "baselineStale": self.baseline_stale,
            "baselineMissing": self.baseline_missing,
            "sourceMessageCount": self.source_message_count,
            "targetMessageCount": self.target_message_count,
        });
        if let Some(conflict) = self.conflict {
            payload["conflict"] = conflict;
        }
        payload
    }
}

/// 把判定结果落成 `SyncOutcome` 的公共部分（各客户端只需提供计数与时间）。
pub(crate) fn outcome_for(
    outcome: DecisionOutcome,
    baseline_missing: bool,
    source_len: usize,
    target_len: usize,
    source_updated_at: String,
    target_updated_at: String,
    target_hash_after: String,
) -> SyncOutcome {
    let conflict = match &outcome.decision {
        Decision::Conflict { index } => Some(json!({
            "index": index,
            "sourceCount": source_len,
            "targetCount": target_len,
        })),
        _ => None,
    };
    match outcome.decision {
        Decision::Noop { target_ahead } => SyncOutcome {
            status: "noop",
            appended: 0,
            overwritten: false,
            conflict: None,
            new_updated_at: if target_updated_at.is_empty() {
                source_updated_at
            } else {
                target_updated_at
            },
            new_baseline_hash: target_hash_after,
            target_ahead,
            baseline_stale: outcome.baseline_stale,
            baseline_missing,
            source_message_count: source_len,
            target_message_count: target_len,
        },
        Decision::Append { from } => SyncOutcome {
            status: "appended",
            appended: source_len.saturating_sub(from),
            overwritten: false,
            conflict: None,
            new_updated_at: source_updated_at,
            new_baseline_hash: target_hash_after,
            target_ahead: false,
            baseline_stale: outcome.baseline_stale,
            baseline_missing,
            source_message_count: source_len,
            target_message_count: target_len,
        },
        Decision::Overwrite => SyncOutcome {
            status: "overwritten",
            appended: 0,
            overwritten: true,
            conflict: None,
            new_updated_at: source_updated_at,
            new_baseline_hash: target_hash_after,
            target_ahead: false,
            baseline_stale: outcome.baseline_stale,
            baseline_missing,
            source_message_count: source_len,
            target_message_count: target_len,
        },
        Decision::Conflict { .. } => SyncOutcome {
            status: "conflict",
            appended: 0,
            overwritten: false,
            conflict,
            new_updated_at: target_updated_at,
            new_baseline_hash: target_hash_after,
            target_ahead: false,
            baseline_stale: outcome.baseline_stale,
            baseline_missing,
            source_message_count: source_len,
            target_message_count: target_len,
        },
    }
}

/// epoch 毫秒 → ISO 8601（本地时区）；无法表示时退回当前时间。
pub(crate) fn epoch_ms_to_iso(ms: i64) -> String {
    chrono::DateTime::from_timestamp_millis(ms)
        .map(|utc| {
            utc.with_timezone(&chrono::Local)
                .to_rfc3339_opts(chrono::SecondsFormat::Secs, false)
        })
        .unwrap_or_else(logging::now_iso)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn digests(items: &[&str]) -> Vec<String> {
        items.iter().map(|item| sha256_hex(item.as_bytes())).collect()
    }

    fn input<'a>(
        source: &'a [String],
        target: &'a [String],
        source_hash: &'a str,
        target_hash: &'a str,
        baseline: Option<&'a str>,
        overwrite: bool,
    ) -> DecisionInput<'a> {
        DecisionInput {
            source,
            target,
            source_hash,
            target_hash,
            baseline_hash: baseline,
            overwrite,
        }
    }

    #[test]
    fn identical_sequences_are_noop() {
        let seq = digests(&["a", "b"]);
        let outcome = decide(&input(&seq, &seq, "h1", "h1", None, false));
        assert_eq!(outcome.decision, Decision::Noop { target_ahead: false });
    }

    #[test]
    fn target_prefix_of_source_appends_the_tail() {
        let source = digests(&["a", "b", "c"]);
        let target = digests(&["a", "b"]);
        let outcome = decide(&input(&source, &target, "s", "t", None, false));
        assert_eq!(outcome.decision, Decision::Append { from: 2 });
    }

    #[test]
    fn source_prefix_of_target_is_target_ahead_without_writes() {
        let source = digests(&["a"]);
        let target = digests(&["a", "b"]);
        let outcome = decide(&input(&source, &target, "s", "t", None, false));
        assert_eq!(outcome.decision, Decision::Noop { target_ahead: true });
    }

    #[test]
    fn divergence_conflicts_without_overwrite_and_reports_index() {
        let source = digests(&["a", "x"]);
        let target = digests(&["a", "y"]);
        let outcome = decide(&input(&source, &target, "s", "t", None, false));
        assert_eq!(outcome.decision, Decision::Conflict { index: 1 });
        assert!(!outcome.baseline_stale);

        let outcome = decide(&input(&source, &target, "s", "t", None, true));
        assert_eq!(outcome.decision, Decision::Overwrite);
    }

    #[test]
    fn baseline_matching_source_means_target_ahead() {
        let source = digests(&["a", "b"]);
        let target = digests(&["a", "c"]);
        let outcome = decide(&input(&source, &target, "baseline-hash", "target-hash", Some("baseline-hash"), false));
        assert_eq!(outcome.decision, Decision::Noop { target_ahead: true });
    }

    #[test]
    fn baseline_matching_target_flags_conflict_for_rewritten_source() {
        let source = digests(&["z"]);
        let target = digests(&["a", "b"]);
        let outcome = decide(&input(&source, &target, "source-hash", "baseline-hash", Some("baseline-hash"), false));
        assert_eq!(outcome.decision, Decision::Conflict { index: 0 });
        assert!(!outcome.baseline_stale);
    }

    #[test]
    fn stale_baseline_is_reported_but_content_rules_still_apply() {
        let source = digests(&["a", "b", "c"]);
        let target = digests(&["a", "b"]);
        // 基线谁都不匹配：前缀关系仍然可以安全追加，但必须标记 stale。
        let outcome = decide(&input(&source, &target, "s", "t", Some("other"), false));
        assert_eq!(outcome.decision, Decision::Append { from: 2 });
        assert!(!outcome.baseline_stale, "前缀判定先于基线，返回时不标 stale");

        let diverged_source = digests(&["a", "x"]);
        let outcome = decide(&input(&diverged_source, &target, "s", "t", Some("other"), false));
        assert_eq!(outcome.decision, Decision::Conflict { index: 1 });
        assert!(outcome.baseline_stale);
    }

    #[test]
    fn sequence_hash_is_stable_and_client_scoped() {
        let seq = digests(&["a", "b"]);
        let first = sequence_hash(Client::Workbuddy, &seq);
        assert_eq!(first, sequence_hash(Client::Workbuddy, &seq));
        assert_ne!(first, sequence_hash(Client::Vscode, &seq));
        assert_ne!(first, sequence_hash(Client::Workbuddy, &digests(&["a"])));
        assert_eq!(first.len(), 64);
    }
}
