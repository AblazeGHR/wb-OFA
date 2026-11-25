//! WorkBuddy 桌面端会话：`workbuddy.db`（元数据）+ `projects/<ws>/<id>.jsonl`（正文）。
//!
//! 只读枚举/详情的 SQL 与列存在性降级对齐上游 `session::list_sessions_for_user_at`；
//! 复制对齐 `copy_one_session` 的**可观测结果**（新 id、归属改写、正文 sessionId 替换、
//! 源会话不动），但不复用它的关联表/操作日志/备份目录（那些都在 `~/.wb-switch`）。

use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};

use wb_switch_core::modules::auth_file;
use wb_switch_core::modules::session as core_session;
use wb_switch_core::modules::variant::WbVariant;

use crate::sessions::sync::SyncError;
use crate::sessions::{
    derived_id, truncate_chars, CopyItemResult, LookupError, SessionDetail, SessionSummary,
};

/// 打开数据库（`read_only` 时绝不做 WAL 恢复写）。
pub(crate) fn open_db(path: &Path, read_only: bool) -> Option<Connection> {
    let conn = if read_only {
        Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).ok()?
    } else {
        Connection::open(path).ok()?
    };
    let _ = conn.busy_timeout(Duration::from_secs(5));
    Some(conn)
}

fn table_exists(conn: &Connection, name: &str) -> bool {
    conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1)",
        [name],
        |row| row.get::<_, i64>(0),
    )
    .unwrap_or(0)
        == 1
}

fn column_exists(conn: &Connection, table: &str, column: &str) -> bool {
    let Ok(mut statement) = conn.prepare(&format!("PRAGMA table_info({table})")) else {
        return false;
    };
    let names: Vec<String> = match statement.query_map([], |row| row.get::<_, String>(1)) {
        Ok(rows) => rows.flatten().collect(),
        Err(_) => return false,
    };
    names.iter().any(|name| name == column)
}

/// 极旧客户端的 `sessions` 表可能没有 `deleted_at` 列：有就按「未删除」过滤，没有就不过滤。
pub(crate) fn live_filter(conn: &Connection) -> &'static str {
    if column_exists(conn, "sessions", "deleted_at") {
        " AND deleted_at IS NULL"
    } else {
        ""
    }
}

pub(crate) fn db_path(root: &Path) -> PathBuf {
    root.join("workbuddy.db")
}

fn projects_dir(root: &Path) -> PathBuf {
    root.join("projects")
}

/// 数据根反推档位（`~/.workbuddy` = cn，`~/.workbuddy-ai` = ai）。
pub fn variant_from_root(root: &Path) -> WbVariant {
    match root.file_name().and_then(|name| name.to_str()) {
        Some(name) if name.eq_ignore_ascii_case(".workbuddy-ai") => WbVariant::Ai,
        _ => WbVariant::Cn,
    }
}

/// 从登录态文件读 `account.uid`（不解密任何 token）。
pub fn uid_from_auth_file(root: &Path) -> Option<String> {
    let variant = variant_from_root(root);
    core_session::current_user_uid_at(&auth_file::auth_file_path(variant))
}

/// 在 `projects/` 下定位会话正文（客户端按 `cwd` 推导目录名，这里只做枚举匹配）。
pub(crate) fn find_body(root: &Path, session_id: &str) -> Option<PathBuf> {
    let projects = projects_dir(root);
    let direct = projects.join(format!("{session_id}.jsonl"));
    if direct.is_file() {
        return Some(direct);
    }
    for entry in std::fs::read_dir(&projects).ok()?.flatten() {
        if !entry.path().is_dir() {
            continue;
        }
        let candidate = entry.path().join(format!("{session_id}.jsonl"));
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

/// 正文统计：行数即消息条数（空行不计），`bytes` 为文件大小。
fn body_stats(body: &Path) -> (u64, u64) {
    let bytes = std::fs::metadata(body).map(|meta| meta.len()).unwrap_or(0);
    let count = std::fs::read_to_string(body)
        .map(|text| {
            text.lines()
                .filter(|line| !line.trim().is_empty())
                .count() as u64
        })
        .unwrap_or(0);
    (count, bytes)
}

/// 从一行 JSONL 里尽力取出用户消息文本（不同客户端版本字段不同）。
fn user_text_from_line(value: &Value) -> Option<String> {
    let kind = value
        .get("type")
        .or_else(|| value.get("role"))
        .and_then(Value::as_str)
        .unwrap_or("");
    if kind != "user" && kind != "human" {
        return None;
    }
    for key in ["text", "content"] {
        if let Some(text) = value.get(key).and_then(Value::as_str) {
            if !text.trim().is_empty() {
                return Some(text.to_string());
            }
        }
    }
    if let Some(message) = value.get("message") {
        if let Some(text) = message.as_str() {
            if !text.trim().is_empty() {
                return Some(text.to_string());
            }
        }
        if let Some(text) = message.get("content").and_then(Value::as_str) {
            return Some(text.to_string());
        }
        if let Some(blocks) = message.get("content").and_then(Value::as_array) {
            let joined = blocks
                .iter()
                .filter_map(|block| block.get("text").and_then(Value::as_str))
                .collect::<Vec<_>>()
                .join(" ");
            if !joined.trim().is_empty() {
                return Some(joined);
            }
        }
    }
    None
}

/// 首条用户消息摘要（截 200 字符）。
fn first_user_message(body: &Path) -> Option<String> {
    let text = std::fs::read_to_string(body).ok()?;
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let Ok(value) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        if let Some(found) = user_text_from_line(&value) {
            return Some(truncate_chars(&found, 200));
        }
    }
    None
}

/// 某账号未删除的会话（db 为准）。
pub fn list(root: &Path, uid: &str) -> Result<Vec<SessionSummary>, crate::switch::RunError> {
    let db = db_path(root);
    if !db.is_file() {
        return Ok(Vec::new());
    }
    let Some(conn) = open_db(&db, true) else {
        return Err(crate::switch::RunError::client_state_error(format!(
            "无法打开会话数据库：{}",
            db.display()
        )));
    };
    if !table_exists(&conn, "sessions") {
        return Ok(Vec::new());
    }
    let has_custom = column_exists(&conn, "sessions", "custom_title");
    let sql = if has_custom {
        "SELECT id, cwd, title, custom_title, updated_at FROM sessions \
         WHERE user_id = ?1 AND deleted_at IS NULL ORDER BY updated_at DESC"
    } else {
        "SELECT id, cwd, title, NULL, updated_at FROM sessions \
         WHERE user_id = ?1 AND deleted_at IS NULL ORDER BY updated_at DESC"
    };
    let Ok(mut statement) = conn.prepare(&sql) else {
        return Ok(Vec::new());
    };
    let rows = statement.query_map([uid], |row| {
        Ok((
            row.get::<_, Option<String>>(0)?,
            row.get::<_, Option<String>>(1)?,
            row.get::<_, Option<String>>(2)?,
            row.get::<_, Option<String>>(3)?,
            row.get::<_, Option<i64>>(4)?,
        ))
    });
    let mut sessions = Vec::new();
    if let Ok(rows) = rows {
        for row in rows.flatten() {
            let (id, _cwd, title, custom_title, updated_at) = row;
            let Some(id) = id.map(|id| id.trim().to_string()).filter(|id| !id.is_empty()) else {
                continue;
            };
            let body = find_body(root, &id)
                .filter(|path| crate::security::check_inside(root, path).is_ok());
            let workspace = body
                .as_deref()
                .and_then(|body| body.parent())
                .and_then(|parent| {
                    parent
                        .file_name()
                        .map(|name| name.to_string_lossy().to_string())
                });
            let (message_count, bytes) = body
                .as_deref()
                .map(body_stats)
                .unwrap_or((0, 0));
            sessions.push(SessionSummary {
                id,
                title: display_title(title, custom_title),
                updated_at: updated_at.unwrap_or(0),
                message_count,
                bytes,
                workspace,
            });
        }
    }
    Ok(sessions)
}

/// 侧栏同款展示名：`custom_title` 优先，其次 `title`。
fn display_title(title: Option<String>, custom_title: Option<String>) -> String {
    let pick = |value: Option<String>| {
        value
            .map(|text| text.trim().to_string())
            .filter(|text| !text.is_empty())
    };
    pick(custom_title)
        .or_else(|| pick(title))
        .unwrap_or_else(|| "(无标题)".to_string())
}

/// 单个会话详情。
pub fn detail(root: &Path, uid: &str, session_id: &str) -> Result<SessionDetail, LookupError> {
    let sessions = list(root, uid).map_err(|error| LookupError::Failed(error.message))?;
    let Some(summary) = sessions.into_iter().find(|item| item.id == session_id) else {
        return Err(LookupError::NotFound);
    };
    let first_user_message = find_body(root, session_id).and_then(|body| first_user_message(&body));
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

/// 复制单个会话：**先正文（临时文件 + rename）再写数据库记录**，失败回滚本条。
pub fn copy_one(
    source_root: &Path,
    target_root: &Path,
    source_uid: &str,
    target_uid: &str,
    session_id: &str,
) -> Result<CopyItemResult, Value> {
    if session_id.is_empty() {
        return Err(copy_error("invalid_request", "会话 id 不能为空"));
    }
    let new_id = derived_id(
        crate::sessions::Client::Workbuddy,
        None,
        session_id,
        target_uid,
    )
    .to_string();

    // ① 源：行必须存在且属于源账号（归属判定只看 sessions.user_id）。
    let source_db = db_path(source_root);
    if !source_db.is_file() {
        return Err(copy_error(
            "session_store_missing",
            format!("源会话数据库不存在：{}", source_db.display()),
        ));
    }
    let Some(source_conn) = open_db(&source_db, true) else {
        return Err(copy_error("session_store_unreadable", "源会话数据库无法打开"));
    };
    let Some(source_row) = read_session_row(&source_conn, session_id, source_uid)
        .map_err(|message| copy_error("session_store_unreadable", message))?
    else {
        return Err(copy_error(
            "session_not_found",
            format!("源账号下不存在该会话: {session_id}"),
        ));
    };
    drop(source_conn);

    // ② 源正文：没有正文的会话复制过去也打不开，直接判失败（与上游一致）。
    let Some(source_body) = find_body(source_root, session_id) else {
        return Err(copy_error(
            "session_body_missing",
            format!("源会话正文缺失（projects/*/{session_id}.jsonl）"),
        ));
    };
    if let Err(reason) = crate::security::check_inside(source_root, &source_body) {
        return Err(copy_error("path_out_of_root", reason));
    }
    let body_text = std::fs::read_to_string(&source_body)
        .map_err(|error| copy_error("session_body_unreadable", format!("读取源正文失败：{error}")))?;

    // ③ 幂等：目标行已存在即视为已复制（确定性 id 保证重放不会产生第二份）。
    let target_db = db_path(target_root);
    if !target_db.is_file() {
        return Err(copy_error(
            "session_store_missing",
            format!("目标会话数据库不存在：{}", target_db.display()),
        ));
    }
    if let Some(conn) = open_db(&target_db, true) {
        let existing = read_session_row(&conn, &new_id, target_uid)
            .map_err(|message| copy_error("session_store_unreadable", message))?;
        if existing.is_some() {
            let repaired = if find_body(target_root, &new_id).is_some() {
                false
            } else {
                write_body(
                    &source_body,
                    source_root,
                    target_root,
                    &new_id,
                    &body_text,
                    session_id,
                )
                .map_err(|error| copy_error("session_body_write_failed", error))?;
                true
            };
            return Ok(CopyItemResult {
                source_id: session_id.to_string(),
                new_id,
                status: "already",
                error: None,
                workspace: relative_workspace(&source_body, source_root),
                had_existing_target: !repaired,
            });
        }
    }

    // ④ 正文：临时文件 + rename（不留半个会话）。
    let target_body_existing = find_body(target_root, &new_id);
    let previous_body = target_body_existing
        .as_ref()
        .and_then(|path| std::fs::read_to_string(path).ok());
    write_body(
        &source_body,
        source_root,
        target_root,
        &new_id,
        &body_text,
        session_id,
    )
    .map_err(|error| copy_error("session_body_write_failed", error))?;

    // ⑤ 元数据：按目标表列序取交集插入（旧版客户端列少的兼容口径）。
    if let Err(message) = insert_session_row(&target_db, &source_row, &new_id, target_uid) {
        // 回滚正文，避免留下「有正文没记录」的孤儿。
        rollback_body(target_root, &new_id, previous_body.as_deref());
        return Err(copy_error("session_row_write_failed", message));
    }

    // ⑥ 写后校验：行存在且归属目标账号。
    let verified = open_db(&target_db, true)
        .and_then(|conn| read_session_row(&conn, &new_id, target_uid).ok().flatten())
        .is_some();
    if !verified {
        delete_session_row(&target_db, &new_id);
        rollback_body(target_root, &new_id, previous_body.as_deref());
        return Err(copy_error(
            "session_row_verify_failed",
            "会话记录写入后不可见，已回滚",
        ));
    }

    Ok(CopyItemResult {
        source_id: session_id.to_string(),
        new_id,
        status: "copied",
        error: None,
        workspace: relative_workspace(&source_body, source_root),
        had_existing_target: previous_body.is_some(),
    })
}

fn relative_workspace(body: &Path, root: &Path) -> Option<String> {
    body.parent()
        .and_then(|parent| parent.strip_prefix(projects_dir(root)).ok())
        .map(|relative| relative.to_string_lossy().to_string())
        .filter(|relative| !relative.is_empty())
}

fn copy_error(kind: &str, message: impl Into<String>) -> Value {
    json!({ "code": kind, "message": message.into() })
}

/// 写副本正文：`{ws}/{new_id}.jsonl`，正文里所有源 id 替换成新 id。
fn write_body(
    source_body: &Path,
    source_root: &Path,
    target_root: &Path,
    new_id: &str,
    body_text: &str,
    source_id: &str,
) -> Result<PathBuf, String> {
    let workspace = relative_workspace(source_body, source_root);
    let parent = match workspace {
        Some(relative) if !relative.is_empty() => projects_dir(target_root).join(relative),
        _ => {
            // 源正文不在 projects/ 下（非常规布局）：目标也放 projects/ 根。
            projects_dir(target_root)
        }
    };
    std::fs::create_dir_all(&parent).map_err(|error| format!("目标工作区目录创建失败：{error}"))?;
    crate::security::check_inside(target_root, &parent)
        .map_err(|reason| format!("目标工作区越界：{reason}"))?;
    let dest = parent.join(format!("{new_id}.jsonl"));
    let tmp = parent.join(format!(
        "{new_id}.jsonl.tmp-{}",
        uuid::Uuid::new_v4().simple()
    ));
    let rewritten = body_text.replace(source_id, new_id);
    std::fs::write(&tmp, rewritten).map_err(|error| {
        let _ = std::fs::remove_file(&tmp);
        format!("写入副本正文失败：{error}")
    })?;
    std::fs::rename(&tmp, &dest).map_err(|error| {
        let _ = std::fs::remove_file(&tmp);
        format!("提交副本正文失败：{error}")
    })?;
    Ok(dest)
}

/// 回滚正文：原来有同 id 文件就按原文重写，没有就删掉。
fn rollback_body(target_root: &Path, new_id: &str, previous: Option<&str>) {
    if let Some(body) = find_body(target_root, new_id) {
        match previous {
            Some(content) => {
                let _ = std::fs::write(&body, content);
            }
            None => {
                let _ = std::fs::remove_file(&body);
            }
        }
    }
}

/// 读取一行会话（列名 + 值，按源表列序）。
pub(crate) fn read_session_row(
    conn: &Connection,
    session_id: &str,
    uid: &str,
) -> Result<Option<Vec<(String, rusqlite::types::Value)>>, String> {
    let live = live_filter(conn);
    let sql = format!("SELECT * FROM sessions WHERE id = ?1 AND user_id = ?2{live}");
    let mut statement = conn.prepare(&sql).map_err(|error| error.to_string())?;
    let columns: Vec<String> = statement
        .column_names()
        .iter()
        .map(|name| name.to_string())
        .collect();
    let mut rows = statement
        .query(rusqlite::params![session_id, uid])
        .map_err(|error| error.to_string())?;
    let Some(row) = rows.next().map_err(|error| error.to_string())? else {
        return Ok(None);
    };
    let values = columns
        .into_iter()
        .enumerate()
        .map(|(index, column)| {
            let value = row
                .get::<_, rusqlite::types::Value>(index)
                .unwrap_or(rusqlite::types::Value::Null);
            (column, value)
        })
        .collect();
    Ok(Some(values))
}

/// 把源行复制为目标账号下的新行（按目标表列取交集）。
fn insert_session_row(
    target_db: &Path,
    source_row: &[(String, rusqlite::types::Value)],
    new_id: &str,
    target_uid: &str,
) -> Result<(), String> {
    let conn = open_db(target_db, false).ok_or_else(|| "目标会话数据库无法打开".to_string())?;
    if !table_exists(&conn, "sessions") {
        return Err("目标会话数据库缺少 sessions 表".to_string());
    }
    let statement = conn
        .prepare("SELECT * FROM sessions LIMIT 0")
        .map_err(|error| error.to_string())?;
    let target_columns: Vec<String> = statement
        .column_names()
        .iter()
        .map(|name| name.to_string())
        .collect();
    drop(statement);

    let now = wb_switch_core::modules::config::now_ms();
    let mut columns = Vec::with_capacity(target_columns.len());
    let mut values: Vec<rusqlite::types::Value> = Vec::with_capacity(target_columns.len());
    for column in &target_columns {
        let Some((_, value)) = source_row.iter().find(|(name, _)| name == column) else {
            continue;
        };
        let value = match column.as_str() {
            "id" => rusqlite::types::Value::Text(new_id.to_string()),
            "user_id" => rusqlite::types::Value::Text(target_uid.to_string()),
            "created_at" | "updated_at" => rusqlite::types::Value::Integer(now),
            "deleted_at" => rusqlite::types::Value::Null,
            _ => value.clone(),
        };
        columns.push(column.clone());
        values.push(value);
    }
    let placeholders = columns
        .iter()
        .map(|_| "?")
        .collect::<Vec<_>>()
        .join(", ");
    let sql = format!(
        "INSERT INTO sessions ({}) VALUES ({placeholders})",
        columns.join(", ")
    );
    let params: Vec<&rusqlite::types::Value> = values.iter().collect();
    // 用 INSERT 而非 REPLACE：新 id 撞库时宁可失败，也不能悄悄覆盖既有会话。
    conn.execute(&sql, rusqlite::params_from_iter(params))
        .map_err(|error| format!("会话记录保存失败：{error}"))?;
    Ok(())
}

fn delete_session_row(target_db: &Path, new_id: &str) {
    if let Some(conn) = open_db(target_db, false) {
        let _ = conn.execute("DELETE FROM sessions WHERE id = ?1", [new_id]);
    }
}

// ---------------------------------------------------------------------------
// 关联同步（保守 append / overwrite）
// ---------------------------------------------------------------------------

/// 会话内容：逐行原文 + 逐行摘要（摘要按「抹掉自身会话 id」规范化，副本之间可比）。
pub(crate) struct Content {
    pub lines: Vec<String>,
    pub digests: Vec<String>,
    pub updated_at: i64,
    pub body: PathBuf,
}

/// 摘要规范化：把自身会话 id 换成占位符，避免「副本换了 id」被误判成内容不同。
fn normalize_line(line: &str, session_id: &str) -> String {
    line.replace(session_id, "<session>")
}

fn read_content(root: &Path, uid: &str, session_id: &str) -> Result<Content, SyncError> {
    let body = find_body(root, session_id).ok_or_else(|| {
        SyncError::Lookup(super::LookupError::NotFound)
    })?;
    crate::security::check_inside(root, &body).map_err(SyncError::failed)?;
    let text = std::fs::read_to_string(&body)
        .map_err(|error| SyncError::io(format!("读取会话正文失败（{}）：{error}", body.display())))?;
    let lines: Vec<String> = text
        .lines()
        .map(|line| line.trim_end_matches('\r').to_string())
        .filter(|line| !line.trim().is_empty())
        .collect();
    let digests = lines
        .iter()
        .map(|line| super::sync::sha256_hex(normalize_line(line, session_id).as_bytes()))
        .collect();
    let updated_at = session_updated_at(root, uid, session_id).unwrap_or(0);
    Ok(Content {
        lines,
        digests,
        updated_at,
        body,
    })
}

/// 目标行的 `updated_at`（毫秒）；读不到返回 `None`。
pub(crate) fn session_updated_at(root: &Path, uid: &str, session_id: &str) -> Option<i64> {
    let conn = open_db(&db_path(root), true)?;
    conn.query_row(
        "SELECT updated_at FROM sessions WHERE id = ?1 AND user_id = ?2",
        rusqlite::params![session_id, uid],
        |row| row.get::<_, Option<i64>>(0),
    )
    .ok()
    .flatten()
}

/// 同步写入后刷新目标行 `updated_at`（不新增/删除行，不碰标题与归属）。
fn touch_session_updated_at(root: &Path, session_id: &str) {
    let Some(conn) = open_db(&db_path(root), false) else {
        return;
    };
    let _ = conn.execute(
        "UPDATE sessions SET updated_at = ?2 WHERE id = ?1",
        rusqlite::params![session_id, wb_switch_core::modules::config::now_ms()],
    );
}

/// 原子写正文（临时文件 + rename）。
fn write_body_atomic(body: &Path, lines: &[String]) -> Result<(), SyncError> {
    let content = if lines.is_empty() {
        String::new()
    } else {
        format!("{}\n", lines.join("\n"))
    };
    let tmp = body.with_file_name(format!(
        "{}.tmp-{}",
        body.file_name()
            .map(|name| name.to_string_lossy().to_string())
            .unwrap_or_else(|| "session".to_string()),
        uuid::Uuid::new_v4().simple()
    ));
    std::fs::write(&tmp, content).map_err(|error| {
        let _ = std::fs::remove_file(&tmp);
        SyncError::io(format!("写入会话正文失败：{error}"))
    })?;
    if let Some(parent) = body.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    std::fs::rename(&tmp, body).map_err(|error| {
        let _ = std::fs::remove_file(&tmp);
        SyncError::io(format!("提交会话正文失败：{error}"))
    })
}

/// 同步单个 WorkBuddy 会话。
#[allow(clippy::too_many_arguments)]
pub(crate) fn sync_one(
    source_root: &Path,
    target_root: &Path,
    source_uid: &str,
    target_uid: &str,
    source_id: &str,
    target_id: &str,
    baseline_hash: Option<&str>,
    overwrite: bool,
) -> Result<super::sync::SyncOutcome, SyncError> {
    use super::sync::{decide, epoch_ms_to_iso, outcome_for, sequence_hash, DecisionInput};

    let source = read_content(source_root, source_uid, source_id)?;
    let target = read_content(target_root, target_uid, target_id)?;
    if source.lines.is_empty() && target.lines.is_empty() {
        return Err(SyncError::failed(format!(
            "源会话正文为空且目标正文为空，无需同步：{source_id}"
        )));
    }

    let source_hash = sequence_hash(super::Client::Workbuddy, &source.digests);
    let target_hash = sequence_hash(super::Client::Workbuddy, &target.digests);
    let outcome = decide(&DecisionInput {
        source: &source.digests,
        target: &target.digests,
        source_hash: &source_hash,
        target_hash: &target_hash,
        baseline_hash,
        overwrite,
    });

    let mut target_count_after = target.lines.len();
    let mut target_hash_after = target_hash.clone();
    match outcome.decision.clone() {
        super::sync::Decision::Noop { .. } | super::sync::Decision::Conflict { .. } => {}
        super::sync::Decision::Append { from } => {
            let mut lines = target.lines.clone();
            for line in &source.lines[from..] {
                lines.push(line.replace(source_id, target_id));
            }
            write_body_atomic(&target.body, &lines)?;
            let digests: Vec<String> = lines
                .iter()
                .map(|line| super::sync::sha256_hex(normalize_line(line, target_id).as_bytes()))
                .collect();
            target_hash_after = sequence_hash(super::Client::Workbuddy, &digests);
            target_count_after = lines.len();
            touch_session_updated_at(target_root, target_id);
        }
        super::sync::Decision::Overwrite => {
            let lines: Vec<String> = source
                .lines
                .iter()
                .map(|line| line.replace(source_id, target_id))
                .collect();
            write_body_atomic(&target.body, &lines)?;
            let digests: Vec<String> = lines
                .iter()
                .map(|line| super::sync::sha256_hex(normalize_line(line, target_id).as_bytes()))
                .collect();
            target_hash_after = sequence_hash(super::Client::Workbuddy, &digests);
            target_count_after = lines.len();
            touch_session_updated_at(target_root, target_id);
        }
    }

    let source_updated = if source.updated_at > 0 {
        epoch_ms_to_iso(source.updated_at)
    } else {
        crate::logging::now_iso()
    };
    let target_updated = if target.updated_at > 0 {
        epoch_ms_to_iso(target.updated_at)
    } else {
        crate::logging::now_iso()
    };
    Ok(outcome_for(
        outcome,
        baseline_hash.is_none(),
        source.lines.len(),
        target_count_after,
        source_updated,
        target_updated,
        target_hash_after,
    ))
}
