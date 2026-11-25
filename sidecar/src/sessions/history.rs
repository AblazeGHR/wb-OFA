//! 「history 树」类客户端的会话：CodeBuddy IDE 与 VS Code CodeBuddy 插件。
//!
//! 两者的存储**同构**，只差客户端段目录名（`codebuddy_ide_session.rs` / `vscode_session.rs` 的结论）：
//!
//! ```text
//! <数据根>/<uid>/<client_dir>/<uid>/history/<工作区目录名>/
//!     index.json                  # {"conversations":[{id,name,type,...}],"current":id}
//!     <会话 id>/index.json        # {"messages":[{id,type,role,isComplete}],"requests":[...]}
//!     <会话 id>/messages/<id>.json
//! ```
//!
//! - IDE：`client_dir = CodeBuddyIDE`，数据根 `%LOCALAPPDATA%\CodeBuddyExtension\Data`；
//! - VS Code 插件：`client_dir = VSCode`，数据根同上。
//!
//! 枚举/复制都按 [SessionStoreSpec] 参数化，一套代码服务两个客户端（会话 id 派生带客户端名，
//! 不会互相撞 id）。复制按上游同一套落盘格式在本 crate 内实现，因为 core 的复制内核
//! `copy_sessions_in_with` 是 `pub(crate)`，且默认策略是「沿用源 id」；本片要求
//! **副本一律取新 id**，因此走上游「id 变更」那条写路径（整目录复制 + 只改写确有引用的 JSON）。

use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use wb_switch_core::modules::vscode_session::{self, SessionStoreSpec};

use crate::sessions::Client;

use crate::sessions::{
    derived_id, truncate_chars, CopyItemResult, LookupError, SessionDetail, SessionSummary,
};

/// 默认数据根（`%LOCALAPPDATA%\CodeBuddyExtension\Data`）。
pub fn default_root(spec: SessionStoreSpec) -> Option<PathBuf> {
    vscode_session::store_data_root(spec)
}

/// 某账号的会话历史根。
pub fn history_root(spec: SessionStoreSpec, root: &Path, uid: &str) -> PathBuf {
    vscode_session::history_root_in(spec, root, uid)
}

pub(crate) fn read_json(path: &Path) -> Option<Value> {
    let text = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

/// 目录内所有 `.json` 文件（递归）。
pub(crate) fn json_files(dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Ok(entries) = std::fs::read_dir(dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                out.extend(json_files(&path));
            } else if path
                .extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
            {
                out.push(path);
            }
        }
    }
    out
}

pub(crate) fn dir_size(dir: &Path) -> u64 {
    let mut total = 0u64;
    if let Ok(entries) = std::fs::read_dir(dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            match std::fs::metadata(&path) {
                Ok(meta) if meta.is_dir() => total += dir_size(&path),
                Ok(meta) => total += meta.len(),
                Err(_) => {}
            }
        }
    }
    total
}

/// 会话消息条数：`index.json` 的 `messages` 长度（缺失时按磁盘消息文件数兜底）。
pub(crate) fn message_count(conversation_dir: &Path) -> u64 {
    if let Some(index) = read_json(&conversation_dir.join("index.json")) {
        if let Some(messages) = index.get("messages").and_then(Value::as_array) {
            return messages.len() as u64;
        }
    }
    std::fs::read_dir(conversation_dir.join("messages"))
        .map(|entries| entries.flatten().count() as u64)
        .unwrap_or(0)
}

/// 列出某账号的会话（含损坏工作区计数）。
pub fn list(
    spec: SessionStoreSpec,
    root: &Path,
    uid: &str,
) -> Result<(Vec<SessionSummary>, usize), crate::switch::RunError> {
    let value = vscode_session::list_sessions_in_store(spec, root, uid);
    let skipped = value
        .get("skipped")
        .and_then(Value::as_u64)
        .unwrap_or(0) as usize;
    let history = history_root(spec, root, uid);
    let mut sessions = Vec::new();
    if let Some(items) = value.get("sessions").and_then(Value::as_array) {
        for item in items {
            let Some(id) = item
                .get("id")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|id| !id.is_empty())
            else {
                continue;
            };
            let workspace = item
                .get("workspaceHash")
                .and_then(Value::as_str)
                .map(str::to_string);
            let conversation_dir = workspace
                .as_deref()
                .map(|hash| history.join(hash).join(id));
            sessions.push(SessionSummary {
                id: id.to_string(),
                title: item
                    .get("title")
                    .and_then(Value::as_str)
                    .unwrap_or("(无标题)")
                    .to_string(),
                updated_at: item.get("updatedAt").and_then(Value::as_i64).unwrap_or(0),
                message_count: conversation_dir
                    .as_deref()
                    .map(message_count)
                    .unwrap_or(0),
                bytes: conversation_dir.as_deref().map(dir_size).unwrap_or(0),
                workspace,
            });
        }
    }
    Ok((sessions, skipped))
}

/// 在目标工作区索引里查会话条目。
fn find_conversation(index: &Value, conversation_id: &str) -> Option<Value> {
    index
        .get("conversations")
        .and_then(Value::as_array)?
        .iter()
        .find(|entry| entry.get("id").and_then(Value::as_str) == Some(conversation_id))
        .cloned()
}

/// 会话所在工作区 hash：索引里有就算命中（避免只按目录名猜）。
pub(crate) fn locate_workspace(
    spec: SessionStoreSpec,
    root: &Path,
    uid: &str,
    conversation_id: &str,
) -> Option<String> {
    let history = history_root(spec, root, uid);
    let entries = std::fs::read_dir(&history).ok()?;
    for entry in entries.flatten() {
        let workspace_dir = entry.path();
        if !workspace_dir.is_dir() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().to_string();
        if workspace_dir.join(conversation_id).is_dir()
            || read_json(&workspace_dir.join("index.json"))
                .and_then(|index| find_conversation(&index, conversation_id))
                .is_some()
        {
            return Some(name);
        }
    }
    None
}

/// 首条用户消息摘要：索引 `messages[]` → 首条 `role=user` → 其消息文件的 `message` 内容。
fn first_user_message(conversation_dir: &Path) -> Option<String> {
    let index = read_json(&conversation_dir.join("index.json"))?;
    let messages = index.get("messages").and_then(Value::as_array)?;
    let user_message = messages
        .iter()
        .find(|message| message.get("role").and_then(Value::as_str) == Some("user"))?;
    let message_id = user_message
        .get("id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|id| !id.is_empty())?;
    let payload = read_json(&conversation_dir.join("messages").join(format!("{message_id}.json")))?;
    // `message` 通常是「字符串化 JSON」：解析后取 content；取不到就退回原始文本。
    let text = payload
        .get("message")
        .and_then(Value::as_str)
        .map(str::to_string)
        .or_else(|| {
            user_message
                .get("text")
                .and_then(Value::as_str)
                .map(str::to_string)
        })?;
    let content = serde_json::from_str::<Value>(&text)
        .ok()
        .and_then(|inner| {
            inner
                .get("content")
                .and_then(Value::as_str)
                .map(str::to_string)
                .or_else(|| {
                    inner
                        .get("content")
                        .and_then(Value::as_array)
                        .map(|blocks| {
                            blocks
                                .iter()
                                .filter_map(|block| block.get("text").and_then(Value::as_str))
                                .collect::<Vec<_>>()
                                .join(" ")
                        })
                })
        })
        .unwrap_or(text);
    Some(truncate_chars(&content, 200))
}

/// 单个会话详情。
pub fn detail(
    spec: SessionStoreSpec,
    root: &Path,
    uid: &str,
    session_id: &str,
) -> Result<SessionDetail, LookupError> {
    let (sessions, _) = list(spec, root, uid).map_err(|error| LookupError::Failed(error.message))?;
    let Some(summary) = sessions.into_iter().find(|item| item.id == session_id) else {
        return Err(LookupError::NotFound);
    };
    let conversation_dir = summary
        .workspace
        .as_deref()
        .map(|hash| history_root(spec, root, uid).join(hash).join(session_id))
        .filter(|dir| crate::security::check_inside(root, dir).is_ok());
    let first_user_message = conversation_dir
        .as_deref()
        .and_then(first_user_message);
    Ok(SessionDetail {
        id: summary.id,
        title: summary.title,
        updated_at: summary.updated_at,
        message_count: summary.message_count,
        bytes: summary.bytes,
        workspace: summary.workspace,
        first_user_message,
    })
}

// ---------------------------------------------------------------------------
// 复制
// ---------------------------------------------------------------------------

/// 递归复制目录（保持相对结构；不跟随符号链接）。
pub(crate) fn copy_dir_recursive(source: &Path, dest: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dest)?;
    for entry in std::fs::read_dir(source)? {
        let entry = entry?;
        let file_type = entry.file_type()?;
        let target = dest.join(entry.file_name());
        if file_type.is_dir() {
            copy_dir_recursive(&entry.path(), &target)?;
        } else if file_type.is_file() {
            std::fs::copy(entry.path(), &target)?;
        }
    }
    Ok(())
}

pub(crate) fn remove_dir_all_if_exists(path: &Path) {
    if path.exists() {
        let _ = std::fs::remove_dir_all(path);
    }
}

/// 递归判断某个 JSON 值里是否存在「恰好等于目标 id」的字符串（含字符串化 JSON 内部）。
fn contains_exact_id(value: &Value, target: &str) -> bool {
    match value {
        Value::String(text) => {
            if text == target {
                return true;
            }
            matches!(
                serde_json::from_str::<Value>(text),
                Ok(inner) if inner.is_object() && contains_exact_id(&inner, target)
            )
        }
        Value::Array(items) => items.iter().any(|item| contains_exact_id(item, target)),
        Value::Object(object) => object.values().any(|item| contains_exact_id(item, target)),
        _ => false,
    }
}

/// 把「恰好等于旧 id」的引用改成新 id（含字符串化 JSON 里的引用）。
fn remap_json_references(value: &Value, old_id: &str, new_id: &str) -> Value {
    match value {
        Value::String(text) => {
            if text == old_id {
                return Value::String(new_id.to_string());
            }
            if let Ok(inner) = serde_json::from_str::<Value>(text) {
                if inner.is_object() && contains_exact_id(&inner, old_id) {
                    return Value::String(remap_json_references(&inner, old_id, new_id).to_string());
                }
            }
            Value::String(text.clone())
        }
        Value::Array(items) => Value::Array(
            items
                .iter()
                .map(|item| remap_json_references(item, old_id, new_id))
                .collect(),
        ),
        Value::Object(object) => Value::Object(
            object
                .iter()
                .map(|(key, item)| (key.clone(), remap_json_references(item, old_id, new_id)))
                .collect(),
        ),
        other => other.clone(),
    }
}

/// 改写副本目录里确实引用了旧 id 的 JSON 文件（未命中的文件保持字节不变）。
pub(crate) fn rewrite_references(dest_dir: &Path, old_id: &str, new_id: &str) {
    for path in json_files(dest_dir) {
        let Ok(text) = std::fs::read_to_string(&path) else {
            continue;
        };
        let Ok(value) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        if !contains_exact_id(&value, old_id) {
            continue;
        }
        let _ = std::fs::write(&path, remap_json_references(&value, old_id, new_id).to_string());
    }
}

/// 并入目标工作区索引：追加条目，并保证 `current` 指向索引内真实存在的会话。
fn merge_workspace_index(index: &mut Value, entry: Value, new_id: &str) {
    if !index.is_object() {
        *index = json!({});
    }
    let Some(object) = index.as_object_mut() else {
        return;
    };
    let conversations = object
        .entry("conversations".to_string())
        .or_insert_with(|| json!([]));
    if !conversations.is_array() {
        *conversations = json!([]);
    }
    if let Some(array) = conversations.as_array_mut() {
        array.push(entry);
    }
    let current_ok = match object.get("current").and_then(Value::as_str) {
        Some(current) => object
            .get("conversations")
            .and_then(Value::as_array)
            .map(|array| {
                array
                    .iter()
                    .any(|item| item.get("id").and_then(Value::as_str) == Some(current))
            })
            .unwrap_or(false),
        None => false,
    };
    if !current_ok {
        object.insert("current".to_string(), json!(new_id));
    }
}

/// 构造并入的条目：复用源条目（保留 name/type/时间），只换 id。
fn conversation_entry(source_entry: Option<&Value>, new_id: &str) -> Value {
    match source_entry.and_then(Value::as_object) {
        Some(object) => {
            let mut entry = object.clone();
            entry.insert("id".to_string(), json!(new_id));
            Value::Object(entry)
        }
        None => json!({
            "id": new_id,
            "type": "craft",
            "name": "",
            "createdAt": Value::Null,
            "lastMessageAt": Value::Null,
        }),
    }
}

/// 原子写索引（临时文件 + rename）。
pub(crate) fn persist_index(path: &Path, value: &Value) -> Result<(), String> {
    let previous = std::fs::read(path).ok();
    let content = serde_json::to_string(value).map_err(|error| error.to_string())?;
    let tmp = path.with_file_name(format!(
        "index.json.tmp-{}",
        uuid::Uuid::new_v4().simple()
    ));
    std::fs::write(&tmp, content).map_err(|error| {
        let _ = std::fs::remove_file(&tmp);
        format!("写入工作区索引失败：{error}")
    })?;
    std::fs::rename(&tmp, path).map_err(|error| {
        let _ = std::fs::remove_file(&tmp);
        format!("提交工作区索引失败：{error}")
    })?;
    let _ = previous;
    Ok(())
}

pub(crate) fn restore_index(path: &Path, previous: Option<&[u8]>) {
    match previous {
        Some(bytes) => {
            let _ = std::fs::write(path, bytes);
        }
        None => {
            let _ = std::fs::remove_file(path);
        }
    }
}

/// 复制单个会话：临时目录 → rename → 合并索引；失败回滚本条。
pub fn copy_one(
    spec: SessionStoreSpec,
    client: Client,
    source_root: &Path,
    target_root: &Path,
    source_uid: &str,
    target_uid: &str,
    session_id: &str,
) -> Result<CopyItemResult, Value> {
    if session_id.is_empty() {
        return Err(copy_error("invalid_request", "会话 id 不能为空"));
    }
    let Some(workspace) = locate_workspace(spec, source_root, source_uid, session_id) else {
        return Err(copy_error(
            "session_not_found",
            format!("源账号下不存在该会话: {session_id}"),
        ));
    };
    let source_dir = history_root(spec, source_root, source_uid)
        .join(&workspace)
        .join(session_id);
    if let Err(reason) = crate::security::check_inside(source_root, &source_dir) {
        return Err(copy_error("path_out_of_root", reason));
    }
    if !source_dir.is_dir() {
        return Err(copy_error(
            "session_body_missing",
            format!("源会话目录不存在: {}", source_dir.display()),
        ));
    }
    // 源索引必须可解析：损坏的源复制过去也打不开（与上游一致，直接判失败）。
    if read_json(&source_dir.join("index.json")).is_none() {
        return Err(copy_error(
            "session_body_corrupt",
            "源会话 index.json 缺失或损坏",
        ));
    }

    let new_id = derived_id(client, Some(&workspace), session_id, target_uid)
    .simple()
    .to_string();

    let target_ws_dir = history_root(spec, target_root, target_uid).join(&workspace);
    if let Err(reason) = crate::security::check_inside(target_root, &target_ws_dir) {
        return Err(copy_error("path_out_of_root", reason));
    }
    let target_index_path = target_ws_dir.join("index.json");
    let mut target_index = read_json(&target_index_path).unwrap_or_else(|| json!({}));

    // 幂等：索引条目与目录都在即视为「已复制」。
    let final_dir = target_ws_dir.join(&new_id);
    if final_dir.is_dir() && find_conversation(&target_index, &new_id).is_some() {
        return Ok(CopyItemResult {
            source_id: session_id.to_string(),
            new_id,
            status: "already",
            error: None,
            workspace: Some(workspace),
            had_existing_target: true,
        });
    }

    std::fs::create_dir_all(&target_ws_dir).map_err(|error| {
        copy_error(
            "session_workspace_create_failed",
            format!("创建目标工作区目录失败：{error}"),
        )
    })?;

    // ① 临时目录写入，避免「半个会话」。
    let tmp_dir = target_ws_dir.join(format!(".tmp-{new_id}"));
    remove_dir_all_if_exists(&tmp_dir);
    if let Err(error) = copy_dir_recursive(&source_dir, &tmp_dir) {
        remove_dir_all_if_exists(&tmp_dir);
        return Err(copy_error(
            "session_body_copy_failed",
            format!("复制会话目录失败：{error}"),
        ));
    }
    rewrite_references(&tmp_dir, session_id, &new_id);

    // ② 原子提交。
    remove_dir_all_if_exists(&final_dir);
    if let Err(error) = std::fs::rename(&tmp_dir, &final_dir) {
        remove_dir_all_if_exists(&tmp_dir);
        return Err(copy_error(
            "session_body_commit_failed",
            format!("提交会话目录失败：{error}"),
        ));
    }

    // ③ 合并工作区索引（写前在内存里备份旧字节）。
    let source_ws_index = read_json(&source_dir.parent().unwrap_or(&source_dir).join("index.json"));
    let source_entry = source_ws_index
        .as_ref()
        .and_then(|index| find_conversation(index, session_id));
    let entry = conversation_entry(source_entry.as_ref(), &new_id);
    // 写前把旧索引留在内存（唯一还原点，不落盘到客户端目录外）。
    let previous_bytes = std::fs::read(&target_index_path).ok();
    merge_workspace_index(&mut target_index, entry, &new_id);
    if let Err(message) = persist_index(&target_index_path, &target_index) {
        // 回滚本条：撤目录 + 还原索引（同工作区其它成功条目不受影响）。
        remove_dir_all_if_exists(&final_dir);
        restore_index(&target_index_path, previous_bytes.as_deref());
        return Err(copy_error("session_index_write_failed", message));
    }

    // ④ 写后校验：目录 + 索引条目都在。
    let verified = final_dir.is_dir()
        && read_json(&target_index_path)
            .map(|index| find_conversation(&index, &new_id).is_some())
            .unwrap_or(false);
    if !verified {
        remove_dir_all_if_exists(&final_dir);
        restore_index(&target_index_path, previous_bytes.as_deref());
        return Err(copy_error(
            "session_copy_verify_failed",
            "会话复制后校验失败，已回滚",
        ));
    }
    Ok(CopyItemResult {
        source_id: session_id.to_string(),
        new_id,
        status: "copied",
        error: None,
        workspace: Some(workspace),
        had_existing_target: false,
    })
}

fn copy_error(kind: &str, message: impl Into<String>) -> Value {
    json!({ "code": kind, "message": message.into() })
}

// ---------------------------------------------------------------------------
// 关联同步（保守 append / overwrite）
// ---------------------------------------------------------------------------

/// 会话内容视图：目录 + 索引 + 逐条消息摘要。
pub(crate) struct Content {
    pub workspace: String,
    pub dir: PathBuf,
    pub index: Value,
    pub message_entries: Vec<Value>,
    pub digests: Vec<String>,
    pub requests: Vec<Value>,
    /// 工作区索引里该会话的 `lastMessageAt`（同步后回写）。
    pub last_message_at: Option<String>,
}

/// 消息摘要规范化：把会话 id 换成占位符，副本之间可比。
fn message_digest(dir: &Path, entry: &Value, conversation_id: &str) -> String {
    let message_id = entry
        .get("id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let path = dir.join("messages").join(format!("{message_id}.json"));
    let normalizer = |text: &str| text.replace(conversation_id, "<conv>");
    match std::fs::read_to_string(&path) {
        Ok(text) => crate::sessions::sync::sha256_hex(normalizer(&text).as_bytes()),
        // 消息文件缺失（未完成的会话）：退化为条目本身的摘要，至少顺序可比。
        Err(_) => crate::sessions::sync::sha256_hex(normalizer(&entry.to_string()).as_bytes()),
    }
}

/// 读取某账号某会话的内容视图。
pub(crate) fn read_content(
    spec: SessionStoreSpec,
    root: &Path,
    uid: &str,
    conversation_id: &str,
) -> Result<Content, crate::sessions::sync::SyncError> {
    use crate::sessions::sync::SyncError;
    let Some(workspace) = locate_workspace(spec, root, uid, conversation_id) else {
        return Err(SyncError::Lookup(crate::sessions::LookupError::NotFound));
    };
    let dir = history_root(spec, root, uid)
        .join(&workspace)
        .join(conversation_id);
    crate::security::check_inside(root, &dir).map_err(SyncError::failed)?;
    let index = read_json(&dir.join("index.json")).ok_or_else(|| {
        SyncError::failed(format!("会话 index.json 缺失或损坏：{}", dir.display()))
    })?;
    let message_entries: Vec<Value> = index
        .get("messages")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let digests = message_entries
        .iter()
        .map(|entry| message_digest(&dir, entry, conversation_id))
        .collect();
    let requests: Vec<Value> = index
        .get("requests")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let last_message_at = read_json(
        &history_root(spec, root, uid)
            .join(&workspace)
            .join("index.json"),
    )
    .and_then(|workspace_index| find_conversation(&workspace_index, conversation_id))
    .and_then(|entry| {
        entry
            .get("lastMessageAt")
            .and_then(Value::as_str)
            .map(str::to_string)
    });
    Ok(Content {
        workspace,
        dir,
        index,
        message_entries,
        digests,
        requests,
        last_message_at,
    })
}

/// 回写目标工作区索引里该会话的 `lastMessageAt`（缺失条目时不动）。
fn touch_workspace_entry(
    spec: SessionStoreSpec,
    root: &Path,
    uid: &str,
    workspace: &str,
    conversation_id: &str,
    last_message_at: Option<&str>,
) -> Result<(), crate::sessions::sync::SyncError> {
    use crate::sessions::sync::SyncError;
    let Some(last_message_at) = last_message_at else {
        return Ok(());
    };
    let index_path = history_root(spec, root, uid)
        .join(workspace)
        .join("index.json");
    let Some(mut index) = read_json(&index_path) else {
        return Ok(());
    };
    let Some(conversations) = index.get_mut("conversations").and_then(Value::as_array_mut) else {
        return Ok(());
    };
    let mut touched = false;
    for entry in conversations.iter_mut() {
        if entry.get("id").and_then(Value::as_str) == Some(conversation_id) {
            entry["lastMessageAt"] = json!(last_message_at);
            touched = true;
            break;
        }
    }
    if touched {
        persist_index(&index_path, &index)
            .map_err(|message| SyncError::io(format!("回写工作区索引失败：{message}")))?;
    }
    Ok(())
}

/// 追加消息：新消息文件 + 索引条目（含引用它们的 `requests`），最后一次性提交索引。
fn append_messages(
    source: &Content,
    target: &Content,
    from: usize,
    source_id: &str,
    target_id: &str,
) -> Result<usize, crate::sessions::sync::SyncError> {
    use crate::sessions::sync::SyncError;

    let target_messages_dir = target.dir.join("messages");
    std::fs::create_dir_all(&target_messages_dir)
        .map_err(|error| SyncError::io(format!("创建消息目录失败：{error}")))?;

    let mut appended_ids: Vec<String> = Vec::new();
    for entry in source.message_entries.iter().skip(from) {
        let message_id = entry
            .get("id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if message_id.is_empty() {
            continue;
        }
        let source_file = source
            .dir
            .join("messages")
            .join(format!("{message_id}.json"));
        if source_file.is_file() {
            let bytes = std::fs::read(&source_file).map_err(|error| {
                SyncError::io(format!("读取源消息失败（{}）：{error}", source_file.display()))
            })?;
            // 消息体里若引用了源会话 id，落到目标时要换成目标 id。
            let text = String::from_utf8_lossy(&bytes).replace(source_id, target_id);
            let target_file = target_messages_dir.join(format!("{message_id}.json"));
            std::fs::write(&target_file, text).map_err(|error| {
                SyncError::io(format!(
                    "写入目标消息失败（{}）：{error}",
                    target_file.display()
                ))
            })?;
        }
        appended_ids.push(message_id);
    }

    // 索引：追加 messages 条目，再补引用这些消息的 requests（按 request id 去重）。
    let mut index = target.index.clone();
    if !index.is_object() {
        index = json!({});
    }
    if let Some(object) = index.as_object_mut() {
        let messages = object.entry("messages").or_insert_with(|| json!([]));
        if !messages.is_array() {
            *messages = json!([]);
        }
        if let Some(array) = messages.as_array_mut() {
            for entry in source.message_entries.iter().skip(from) {
                let id = entry.get("id").and_then(Value::as_str).unwrap_or("");
                let duplicate = array
                    .iter()
                    .any(|existing| existing.get("id").and_then(Value::as_str) == Some(id));
                if !duplicate {
                    array.push(entry.clone());
                }
            }
        }
    }
    {
        let existing_requests: Vec<String> = index
            .get("requests")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|item| item.get("id").and_then(Value::as_str).map(str::to_string))
                    .collect()
            })
            .unwrap_or_default();
        let new_requests: Vec<Value> = source
            .requests
            .iter()
            .filter(|request| {
                let request_id = request.get("id").and_then(Value::as_str).unwrap_or("");
                if existing_requests.iter().any(|existing| existing == request_id) {
                    return false;
                }
                // 只补「引用了本次追加消息」的请求，避免把源的整段历史请求搬过来。
                request
                    .get("messages")
                    .and_then(Value::as_array)
                    .map(|ids| {
                        ids.iter().any(|id| {
                            id.as_str().map(|id| {
                                appended_ids.iter().any(|appended| appended == id)
                            })
                            .unwrap_or(false)
                        })
                    })
                    .unwrap_or(false)
            })
            .cloned()
            .collect();
        if !new_requests.is_empty() {
            if let Some(object) = index.as_object_mut() {
                let requests = object.entry("requests").or_insert_with(|| json!([]));
                if let Some(array) = requests.as_array_mut() {
                    array.extend(new_requests);
                }
            }
        }
    }
    persist_index(&target.dir.join("index.json"), &index)
        .map_err(|message| SyncError::io(format!("写入目标会话索引失败：{message}")))?;
    Ok(appended_ids.len())
}

/// 用源内容整体覆盖目标会话目录（保留目标会话 id）。
fn overwrite_conversation(
    source: &Content,
    target: &Content,
    source_id: &str,
    target_id: &str,
) -> Result<(), crate::sessions::sync::SyncError> {
    use crate::sessions::sync::SyncError;

    let workspace_dir = target
        .dir
        .parent()
        .ok_or_else(|| SyncError::failed("目标会话目录没有父目录"))?
        .to_path_buf();
    let suffix = uuid::Uuid::new_v4().simple().to_string();
    let tmp_dir = workspace_dir.join(format!(".tmp-{target_id}-{suffix}"));
    let bak_dir = workspace_dir.join(format!(".bak-{target_id}-{suffix}"));
    remove_dir_all_if_exists(&tmp_dir);
    copy_dir_recursive(&source.dir, &tmp_dir)
        .map_err(|error| SyncError::io(format!("复制源会话目录失败：{error}")))?;
    // 副本内部对源会话 id 的引用要换成目标 id。
    rewrite_references(&tmp_dir, source_id, target_id);

    // 旧目录先改名成备份：rename 不覆盖非空目录，且这样失败时能还原。
    if target.dir.exists() {
        std::fs::rename(&target.dir, &bak_dir)
            .map_err(|error| SyncError::io(format!("备份目标会话目录失败：{error}")))?;
    }
    if let Err(error) = std::fs::rename(&tmp_dir, &target.dir) {
        // 提交失败：还原旧目录，清理临时目录。
        let _ = std::fs::rename(&bak_dir, &target.dir);
        remove_dir_all_if_exists(&tmp_dir);
        return Err(SyncError::io(format!("提交覆盖后的会话目录失败：{error}")));
    }
    remove_dir_all_if_exists(&bak_dir);
    Ok(())
}

/// 同步单个 history 类客户端会话（CodeBuddy IDE / VS Code 插件）。
#[allow(clippy::too_many_arguments)]
pub(crate) fn sync_one(
    spec: SessionStoreSpec,
    client: Client,
    source_root: &Path,
    target_root: &Path,
    source_uid: &str,
    target_uid: &str,
    source_id: &str,
    target_id: &str,
    baseline_hash: Option<&str>,
    overwrite: bool,
) -> Result<crate::sessions::sync::SyncOutcome, crate::sessions::sync::SyncError> {
    use crate::sessions::sync::{decide, outcome_for, sequence_hash, DecisionInput};

    let source = read_content(spec, source_root, source_uid, source_id)?;
    let target = read_content(spec, target_root, target_uid, target_id)?;
    let source_hash = sequence_hash(client, &source.digests);
    let target_hash = sequence_hash(client, &target.digests);
    let outcome = decide(&DecisionInput {
        source: &source.digests,
        target: &target.digests,
        source_hash: &source_hash,
        target_hash: &target_hash,
        baseline_hash,
        overwrite,
    });

    let mut target_count_after = target.message_entries.len();
    let mut target_hash_after = target_hash.clone();
    match outcome.decision.clone() {
        crate::sessions::sync::Decision::Noop { .. }
        | crate::sessions::sync::Decision::Conflict { .. } => {}
        crate::sessions::sync::Decision::Append { from } => {
            append_messages(&source, &target, from, source_id, target_id)?;
            let mut digests = target.digests.clone();
            for entry in source.message_entries.iter().skip(from) {
                digests.push(message_digest(&source.dir, entry, source_id));
            }
            target_hash_after = sequence_hash(client, &digests);
            target_count_after = digests.len();
            touch_workspace_entry(
                spec,
                target_root,
                target_uid,
                &target.workspace,
                target_id,
                source.last_message_at.as_deref(),
            )?;
        }
        crate::sessions::sync::Decision::Overwrite => {
            overwrite_conversation(&source, &target, source_id, target_id)?;
            let mut digests = Vec::with_capacity(source.message_entries.len());
            for entry in &source.message_entries {
                digests.push(message_digest(&source.dir, entry, source_id));
            }
            target_hash_after = sequence_hash(client, &digests);
            target_count_after = digests.len();
            touch_workspace_entry(
                spec,
                target_root,
                target_uid,
                &target.workspace,
                target_id,
                source.last_message_at.as_deref(),
            )?;
        }
    }

    let source_updated = source
        .last_message_at
        .clone()
        .unwrap_or_else(crate::logging::now_iso);
    let target_updated = target
        .last_message_at
        .clone()
        .unwrap_or_else(crate::logging::now_iso);
    Ok(outcome_for(
        outcome,
        baseline_hash.is_none(),
        source.message_entries.len(),
        target_count_after,
        source_updated,
        target_updated,
        target_hash_after,
    ))
}
