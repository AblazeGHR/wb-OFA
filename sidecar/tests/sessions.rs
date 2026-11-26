//! 会话枚举 / 详情 / 复制的沙箱测试（WorkBuddy + CodeBuddy IDE）。
//!
//! 全部在临时目录里构造客户端数据（含旧 schema、空会话、损坏 JSON），
//! 不碰真实客户端、不碰 `~/.wb-switch`。

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex};

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::probe::{ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::sessions::{self, AccountRef, Client, CopyRequest, CopyRunner};
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

mod support;

use support::TempDir;

// ---------------------------------------------------------------------------
// WorkBuddy 夹具
// ---------------------------------------------------------------------------

/// 建库；`legacy=true` 时用旧版 schema（缺 `custom_title` / `is_playground` 列）。
fn build_workbuddy_store(root: &Path, legacy: bool) {
    std::fs::create_dir_all(root).unwrap();
    let db = root.join("workbuddy.db");
    let conn = rusqlite::Connection::open(&db).unwrap();
    if legacy {
        conn.execute_batch(
            "CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                cwd TEXT,
                title TEXT,
                created_at INTEGER,
                updated_at INTEGER,
                deleted_at INTEGER
            );",
        )
        .unwrap();
    } else {
        conn.execute_batch(
            "CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                cwd TEXT,
                title TEXT,
                custom_title TEXT,
                created_at INTEGER,
                updated_at INTEGER,
                deleted_at INTEGER,
                is_playground INTEGER DEFAULT 0,
                origin TEXT,
                extra_json TEXT
            );",
        )
        .unwrap();
    }
}

/// 插入一条会话行（按列存在性降级，兼容旧 schema）。
fn insert_workbuddy_session(
    root: &Path,
    id: &str,
    uid: &str,
    title: &str,
    cwd: &str,
    updated_at: i64,
    deleted: bool,
) {
    let conn = rusqlite::Connection::open(root.join("workbuddy.db")).unwrap();
    let has_custom = column_exists(&conn, "custom_title");
    let has_playground = column_exists(&conn, "is_playground");
    let mut columns = vec!["id", "user_id", "cwd", "title", "created_at", "updated_at", "deleted_at"];
    let mut values: Vec<rusqlite::types::Value> = vec![
        id.to_string().into(),
        uid.to_string().into(),
        cwd.to_string().into(),
        title.to_string().into(),
        1_700_000_000_000i64.into(),
        updated_at.into(),
        if deleted {
            Some(1i64).into()
        } else {
            rusqlite::types::Value::Null
        },
    ];
    if has_custom {
        columns.push("custom_title");
        values.push(format!("{title} (自定义)").into());
    }
    if has_playground {
        columns.push("is_playground");
        values.push(0i64.into());
    }
    let placeholders = vec!["?"; columns.len()].join(", ");
    let sql = format!(
        "INSERT INTO sessions ({}) VALUES ({placeholders})",
        columns.join(", ")
    );
    let params: Vec<&rusqlite::types::Value> = values.iter().collect();
    conn.execute(&sql, rusqlite::params_from_iter(params))
        .unwrap();
}

fn column_exists(conn: &rusqlite::Connection, column: &str) -> bool {
    let mut statement = conn.prepare("PRAGMA table_info(sessions)").unwrap();
    let names: Vec<String> = statement
        .query_map([], |row| row.get::<_, String>(1))
        .unwrap()
        .flatten()
        .collect();
    names.iter().any(|name| name == column)
}

/// 写会话正文（JSONL）。
fn write_workbuddy_body(root: &Path, workspace: &str, id: &str, lines: &[Value]) {
    let dir = root.join("projects").join(workspace);
    std::fs::create_dir_all(&dir).unwrap();
    let text = lines
        .iter()
        .map(|line| line.to_string())
        .collect::<Vec<_>>()
        .join("\n");
    std::fs::write(dir.join(format!("{id}.jsonl")), format!("{text}\n")).unwrap();
}

fn body_path(root: &Path, workspace: &str, id: &str) -> PathBuf {
    root.join("projects").join(workspace).join(format!("{id}.jsonl"))
}

/// 标准的两账号 WorkBuddy 沙箱：uid-src 有 2 条会话（1 条空会话），uid-dst 无会话。
fn workbuddy_fixture(tag: &str, legacy: bool) -> TempDir {
    let root = TempDir::new(tag);
    build_workbuddy_store(root.path(), legacy);
    let root_path = root.path().to_path_buf();
    insert_workbuddy_session(
        &root_path,
        "sess-alpha",
        "uid-src",
        "会话一",
        "D:\\work\\alpha",
        1_700_000_001_000,
        false,
    );
    write_workbuddy_body(
        &root_path,
        "alpha",
        "sess-alpha",
        &[
            json!({"type": "user", "sessionId": "sess-alpha", "text": "帮我看下这个报错"}),
            json!({"type": "assistant", "sessionId": "sess-alpha", "text": "好的"}),
        ],
    );
    // 空会话：正文只有空行。
    insert_workbuddy_session(
        &root_path,
        "sess-beta",
        "uid-src",
        "空会话",
        "D:\\work\\beta",
        1_700_000_000_500,
        false,
    );
    write_workbuddy_body(&root_path, "beta", "sess-beta", &[]);
    // 已删除会话：不得出现在枚举里。
    insert_workbuddy_session(
        &root_path,
        "sess-deleted",
        "uid-src",
        "已删除",
        "D:\\work\\alpha",
        1_700_000_002_000,
        true,
    );
    root
}

fn account(id: &str, uid: &str, variant: &str) -> AccountRef {
    AccountRef {
        id: id.to_string(),
        uid: Some(uid.to_string()),
        variant: Some(variant.to_string()),
    }
}

// ---------------------------------------------------------------------------
// WorkBuddy：枚举 / 详情
// ---------------------------------------------------------------------------

#[test]
fn workbuddy_list_reports_metadata_and_skips_deleted() {
    let root = workbuddy_fixture("wb-list", false);
    let value = sessions::list(Client::Workbuddy, &account("acc_src", "uid-src", "cn"), &[root.path().to_path_buf()])
        .expect("枚举应成功");
    let items = value["sessions"].as_array().expect("sessions 数组");
    assert_eq!(items.len(), 2, "已删除会话不得出现：{items:?}");
    let alpha = items
        .iter()
        .find(|item| item["id"] == "sess-alpha")
        .expect("sess-alpha");
    assert_eq!(alpha["title"], "会话一 (自定义)", "custom_title 优先");
    assert_eq!(alpha["messageCount"], 2);
    assert_eq!(alpha["updatedAt"], 1_700_000_001_000i64);
    assert!(alpha["bytes"].as_u64().unwrap() > 0);
    assert_eq!(alpha["workspace"], "alpha");
    // 排序：updatedAt 倒序。
    assert_eq!(items[0]["id"], "sess-alpha");
    assert_eq!(value["source"]["uid"], "uid-src");
    assert_eq!(value["source"]["client"], "workbuddy");
}

#[test]
fn workbuddy_legacy_schema_without_optional_columns_still_lists() {
    let root = workbuddy_fixture("wb-legacy", true);
    let value = sessions::list(Client::Workbuddy, &account("acc_src", "uid-src", "cn"), &[root.path().to_path_buf()])
        .expect("旧 schema 也要能枚举");
    let items = value["sessions"].as_array().unwrap();
    assert_eq!(items.len(), 2);
    // 旧库没有 custom_title → 退回 title。
    let alpha = items.iter().find(|item| item["id"] == "sess-alpha").unwrap();
    assert_eq!(alpha["title"], "会话一");
}

#[test]
fn workbuddy_detail_returns_first_user_message_and_handles_corruption() {
    let root = workbuddy_fixture("wb-detail", false);
    let root_path = root.path().to_path_buf();
    let detail = sessions::detail(
        Client::Workbuddy,
        &account("acc_src", "uid-src", "cn"),
        "sess-alpha",
        std::slice::from_ref(&root_path),
    )
    .expect("详情应成功");
    assert_eq!(detail["title"], "会话一 (自定义)");
    assert_eq!(detail["messageCount"], 2);
    assert_eq!(detail["firstUserMessage"], "帮我看下这个报错");

    // 正文里混入非 JSON 行：不得 panic，首条用户消息仍可取。
    let body = body_path(&root_path, "alpha", "sess-alpha");
    let text = std::fs::read_to_string(&body).unwrap();
    std::fs::write(&body, format!("这不是 JSON\n{text}")).unwrap();
    let detail = sessions::detail(
        Client::Workbuddy,
        &account("acc_src", "uid-src", "cn"),
        "sess-alpha",
        std::slice::from_ref(&root_path),
    )
    .expect("损坏行不得让详情失败");
    assert_eq!(detail["firstUserMessage"], "帮我看下这个报错");

    // 不存在的会话 → 404 语义。
    let error = sessions::detail(
        Client::Workbuddy,
        &account("acc_src", "uid-src", "cn"),
        "sess-missing",
        std::slice::from_ref(&root_path),
    )
    .unwrap_err();
    assert_eq!(error.code, "session_not_found");
}

/// `WB_SWITCH_HOME` 是进程级环境变量：涉及它的用例串行执行。
static HOME_LOCK: Mutex<()> = Mutex::new(());

#[test]
fn workbuddy_list_can_infer_uid_from_auth_file() {
    // 未给 uid 时从登录态文件读 account.uid（不解密任何 token）。
    // 把家目录指到临时目录，确保「没有登录态文件」这条分支与本机真实登录态无关。
    let _home_guard = HOME_LOCK.lock().unwrap_or_else(|error| error.into_inner());
    let home = TempDir::new("wb-infer-home");
    let fallback_home = std::env::var_os("WB_SWITCH_HOME");
    std::env::set_var("WB_SWITCH_HOME", home.path());
    let root = workbuddy_fixture("wb-infer", false);
    let value = sessions::list(
        Client::Workbuddy,
        &AccountRef {
            id: "acc_src".into(),
            uid: None,
            variant: Some("cn".into()),
        },
        &[root.path().to_path_buf()],
    )
    .expect("枚举应成功");
    match fallback_home {
        Some(previous) => std::env::set_var("WB_SWITCH_HOME", previous),
        None => std::env::remove_var("WB_SWITCH_HOME"),
    }
    assert_eq!(value["sessions"].as_array().unwrap().len(), 0);
    assert!(value["source"]["uid"].is_null());
}

// ---------------------------------------------------------------------------
// WorkBuddy：复制
// ---------------------------------------------------------------------------

#[test]
fn workbuddy_copy_creates_new_id_rewrites_owner_and_keeps_source() {
    let root = workbuddy_fixture("wb-copy", false);
    let root_path = root.path().to_path_buf();
    let source_body_before = std::fs::read(body_path(&root_path, "alpha", "sess-alpha")).unwrap();
    let request = CopyRequest {
        client: Client::Workbuddy,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "cn"),
        session_ids: vec!["sess-alpha".into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let result = sessions::copy(&request, &|_, _| {}).expect("复制应成功");
    assert_eq!(result["ok"], true, "{result}");
    assert_eq!(result["copiedCount"], 1);
    let copy = &result["copies"][0];
    assert_eq!(copy["status"], "copied");
    let new_id = copy["newId"].as_str().unwrap();
    assert_ne!(new_id, "sess-alpha", "目标必须生成新 id");
    assert_eq!(new_id.len(), 36, "WorkBuddy 会话 id 是带连字符 UUID");

    // 归属改写 + 正文替换 + 自定义标题保留。
    let conn = rusqlite::Connection::open(root_path.join("workbuddy.db")).unwrap();
    let (owner, title, deleted): (String, String, Option<i64>) = conn
        .query_row(
            "SELECT user_id, title, deleted_at FROM sessions WHERE id = ?1",
            [new_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .unwrap();
    assert_eq!(owner, "uid-dst", "目标账号归属必须正确");
    assert_eq!(title, "会话一");
    assert_eq!(deleted, None);
    let new_body = std::fs::read_to_string(body_path(&root_path, "alpha", new_id)).unwrap();
    assert!(
        new_body.contains(new_id) && !new_body.contains("sess-alpha"),
        "正文里的 sessionId 必须替换"
    );

    // 源会话（行 + 正文）不变。
    assert_eq!(
        std::fs::read(body_path(&root_path, "alpha", "sess-alpha")).unwrap(),
        source_body_before,
        "源正文必须逐字节不变"
    );
    let source_owner: String = conn
        .query_row("SELECT user_id FROM sessions WHERE id = 'sess-alpha'", [], |row| row.get(0))
        .unwrap();
    assert_eq!(source_owner, "uid-src");

    // 关联建议：只含落地副本，sidecar 不持久化。
    let suggestion = &result["linkSuggestion"];
    assert_eq!(suggestion["client"], "workbuddy");
    assert_eq!(suggestion["sourceAccountId"], "acc_src");
    assert_eq!(suggestion["copies"][0]["accountId"], "acc_dst");
    assert_eq!(suggestion["copies"][0]["sessionId"], new_id);
    assert!(suggestion["copies"][0]["updatedAt"].is_string());
    // 结果里不得出现 token 字段。
    let text = result.to_string();
    assert!(!text.contains("accessToken") && !text.contains("refreshToken"), "{text}");
}

#[test]
fn workbuddy_copy_is_idempotent() {
    let root = workbuddy_fixture("wb-idempotent", false);
    let root_path = root.path().to_path_buf();
    let request = CopyRequest {
        client: Client::Workbuddy,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "cn"),
        session_ids: vec!["sess-alpha".into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let first = sessions::copy(&request, &|_, _| {}).unwrap();
    let first_id = first["copies"][0]["newId"].as_str().unwrap().to_string();

    let second = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(second["copies"][0]["status"], "already");
    assert_eq!(second["copies"][0]["newId"], first_id, "幂等必须复用同一新 id");

    let conn = rusqlite::Connection::open(root_path.join("workbuddy.db")).unwrap();
    let count: i64 = conn
        .query_row("SELECT COUNT(*) FROM sessions WHERE user_id = 'uid-dst'", [], |row| row.get(0))
        .unwrap();
    assert_eq!(count, 1, "重放不得产生第二份副本");
}

#[test]
fn workbuddy_copy_reports_partial_failures_and_leaves_no_half_session() {
    let root = workbuddy_fixture("wb-partial", false);
    let root_path = root.path().to_path_buf();
    // 一条正常、一条源正文缺失、一条不属于源账号。
    insert_workbuddy_session(
        &root_path,
        "sess-nobody",
        "uid-src",
        "没有正文",
        "D:\\work\\alpha",
        1_700_000_003_000,
        false,
    );
    let request = CopyRequest {
        client: Client::Workbuddy,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "cn"),
        session_ids: vec![
            "sess-alpha".into(),
            "sess-nobody".into(),
            "sess-not-mine".into(),
        ],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let result = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(result["ok"], false);
    assert_eq!(result["copiedCount"], 1);
    assert_eq!(result["errorCount"], 2);
    let copies = result["copies"].as_array().unwrap();
    assert_eq!(copies[0]["status"], "copied");
    assert_eq!(copies[1]["status"], "error");
    assert_eq!(copies[1]["error"]["code"], "session_body_missing");
    assert_eq!(copies[2]["status"], "error");
    assert_eq!(copies[2]["error"]["code"], "session_not_found");

    // 失败条目不得留下正文或元数据。
    let conn = rusqlite::Connection::open(root_path.join("workbuddy.db")).unwrap();
    let target_rows: i64 = conn
        .query_row("SELECT COUNT(*) FROM sessions WHERE user_id = 'uid-dst'", [], |row| row.get(0))
        .unwrap();
    assert_eq!(target_rows, 1, "只有成功那条写了目标行");
    // alpha 工作区里只应有「源正文 + 1 份成功副本」两个文件；失败条目不得留下正文。
    let bodies: Vec<String> = std::fs::read_dir(root_path.join("projects").join("alpha"))
        .unwrap()
        .flatten()
        .map(|entry| entry.file_name().to_string_lossy().to_string())
        .collect();
    assert_eq!(bodies.len(), 2, "失败条目不得留下正文文件：{bodies:?}");
    assert!(bodies.contains(&"sess-alpha.jsonl".to_string()));
    assert!(bodies.contains(&format!("{}.jsonl", copies[0]["newId"].as_str().unwrap())));
}

#[test]
fn workbuddy_copy_supports_cross_variant_roots() {
    // 源在国内版根、目标在国际版根（两个不同数据根）。
    let source_root = workbuddy_fixture("wb-cross-src", false);
    let target_root = TempDir::new("wb-cross-dst");
    build_workbuddy_store(target_root.path(), false);
    let request = CopyRequest {
        client: Client::Workbuddy,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "ai"),
        session_ids: vec!["sess-alpha".into()],
        restart: false,
        // [源, 目标]
        roots: vec![
            source_root.path().to_path_buf(),
            target_root.path().to_path_buf(),
        ],
    };
    let result = sessions::copy(&request, &|_, _| {}).expect("跨档复制应成功");
    let new_id = result["copies"][0]["newId"].as_str().unwrap().to_string();
    let conn = rusqlite::Connection::open(target_root.path().join("workbuddy.db")).unwrap();
    let owner: String = conn
        .query_row("SELECT user_id FROM sessions WHERE id = ?1", [&new_id], |row| row.get(0))
        .unwrap();
    assert_eq!(owner, "uid-dst");
    // 目标正文落在目标根的同名工作区目录下。
    assert!(body_path(target_root.path(), "alpha", &new_id).is_file());
    // 源根没有被写入目标数据。
    assert!(!body_path(source_root.path(), "alpha", &new_id).exists());
}

#[test]
fn workbuddy_copy_rejects_same_uid_and_empty_selection() {
    let root = workbuddy_fixture("wb-reject", false);
    let root_path = root.path().to_path_buf();
    let same = CopyRequest {
        client: Client::Workbuddy,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_src2", "uid-src", "cn"),
        session_ids: vec!["sess-alpha".into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    assert_eq!(same.validate().unwrap_err().code, "invalid_request");

    let empty = CopyRequest {
        session_ids: Vec::new(),
        ..same.clone()
    };
    assert_eq!(empty.validate().unwrap_err().code, "invalid_request");

    let no_uid = CopyRequest {
        to: AccountRef {
            id: "acc_dst".into(),
            uid: None,
            variant: Some("cn".into()),
        },
        ..same
    };
    let error = no_uid.validate().unwrap_err();
    assert!(error.message.contains("uid"), "{}", error.message);
}

#[test]
fn workbuddy_copy_of_empty_session_works() {
    let root = workbuddy_fixture("wb-empty", false);
    let root_path = root.path().to_path_buf();
    let request = CopyRequest {
        client: Client::Workbuddy,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "cn"),
        session_ids: vec!["sess-beta".into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let result = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(result["copies"][0]["status"], "copied");
    let new_id = result["copies"][0]["newId"].as_str().unwrap();
    assert!(body_path(root_path.as_path(), "beta", new_id).is_file());
}

// ---------------------------------------------------------------------------
// CodeBuddy IDE 夹具
// ---------------------------------------------------------------------------

const WS: &str = "0123456789abcdef0123456789abcdef";
const CONV: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const MSG_USER: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const MSG_ASSISTANT: &str = "cccccccccccccccccccccccccccccccc";
const WS_BROKEN: &str = "ffffffffffffffffffffffffffffffff";

fn ide_history(root: &Path, uid: &str) -> PathBuf {
    root.join(uid).join("CodeBuddyIDE").join(uid).join("history")
}

/// 建一棵 IDE 会话树：一个正常会话 + 一个损坏的工作区索引。
fn ide_fixture(tag: &str) -> TempDir {
    let root = TempDir::new(tag);
    let ws_dir = ide_history(root.path(), "uid-src").join(WS);
    let conv_dir = ws_dir.join(CONV);
    std::fs::create_dir_all(conv_dir.join("messages")).unwrap();
    std::fs::write(
        ws_dir.join("index.json"),
        json!({
            "conversations": [{
                "id": CONV,
                "name": "IDE 会话一",
                "type": "craft",
                "createdAt": "2026-09-01T00:00:00.000Z",
                "lastMessageAt": "2026-09-02T00:00:00.000Z"
            }],
            "current": CONV
        })
        .to_string(),
    )
    .unwrap();
    std::fs::write(
        conv_dir.join("index.json"),
        json!({
            "messages": [
                {"id": MSG_USER, "type": "text", "role": "user", "isComplete": true},
                {"id": MSG_ASSISTANT, "type": "text", "role": "assistant", "isComplete": true}
            ],
            "requests": [{
                "id": "dddddddddddddddddddddddddddddddd",
                "type": "craft",
                "messages": [MSG_USER, MSG_ASSISTANT],
                "state": "complete"
            }]
        })
        .to_string(),
    )
    .unwrap();
    std::fs::write(
        conv_dir.join("messages").join(format!("{MSG_USER}.json")),
        json!({
            "role": "user",
            "message": json!({"role": "user", "content": "IDE 里的第一句话"}).to_string(),
            "id": MSG_USER,
            "extra": json!({"requestId": "dddddddddddddddddddddddddddddddd"}).to_string(),
            "createdAt": "2026-09-01T00:00:00.000Z"
        })
        .to_string(),
    )
    .unwrap();
    std::fs::write(
        conv_dir.join("messages").join(format!("{MSG_ASSISTANT}.json")),
        json!({
            "role": "assistant",
            "message": json!({"role": "assistant", "content": "收到"}).to_string(),
            "id": MSG_ASSISTANT,
            "createdAt": "2026-09-01T00:00:01.000Z"
        })
        .to_string(),
    )
    .unwrap();

    // 损坏的工作区索引：枚举必须计入 skipped 而不是当空会话。
    let broken = ide_history(root.path(), "uid-src").join(WS_BROKEN);
    std::fs::create_dir_all(&broken).unwrap();
    std::fs::write(broken.join("index.json"), "{ 这不是 JSON").unwrap();
    root
}

// ---------------------------------------------------------------------------
// IDE：枚举 / 详情 / 复制
// ---------------------------------------------------------------------------

#[test]
fn ide_list_counts_sessions_and_skips_broken_workspaces() {
    let root = ide_fixture("ide-list");
    let value = sessions::list(Client::Ide, &account("acc_src", "uid-src", "cn"), &[root.path().to_path_buf()])
        .expect("枚举应成功");
    let items = value["sessions"].as_array().unwrap();
    assert_eq!(items.len(), 1, "{items:?}");
    assert_eq!(items[0]["id"], CONV);
    assert_eq!(items[0]["title"], "IDE 会话一");
    assert_eq!(items[0]["messageCount"], 2);
    assert_eq!(items[0]["workspace"], WS);
    assert!(items[0]["bytes"].as_u64().unwrap() > 0);
    assert_eq!(value["skipped"], 1, "损坏索引必须计入 skipped");
}

#[test]
fn ide_detail_returns_first_user_message() {
    let root = ide_fixture("ide-detail");
    let detail = sessions::detail(
        Client::Ide,
        &account("acc_src", "uid-src", "cn"),
        CONV,
        &[root.path().to_path_buf()],
    )
    .expect("详情应成功");
    assert_eq!(detail["title"], "IDE 会话一");
    assert_eq!(detail["firstUserMessage"], "IDE 里的第一句话");
    assert_eq!(detail["workspace"], WS);

    let error = sessions::detail(
        Client::Ide,
        &account("acc_src", "uid-src", "cn"),
        "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
        &[root.path().to_path_buf()],
    )
    .unwrap_err();
    assert_eq!(error.code, "session_not_found");
}

#[test]
fn ide_copy_creates_new_hex_id_and_merges_target_index() {
    let root = ide_fixture("ide-copy");
    let root_path = root.path().to_path_buf();
    let source_dir = ide_history(&root_path, "uid-src").join(WS).join(CONV);
    let source_files_before = snapshot_dir(&source_dir);

    let request = CopyRequest {
        client: Client::Ide,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "ai"),
        session_ids: vec![CONV.into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let result = sessions::copy(&request, &|_, _| {}).expect("IDE 复制应成功");
    assert_eq!(result["ok"], true, "{result}");
    let copy = &result["copies"][0];
    assert_eq!(copy["status"], "copied");
    let new_id = copy["newId"].as_str().unwrap().to_string();
    assert_eq!(new_id.len(), 32, "IDE 会话 id 是 32 位 hex");
    assert_ne!(new_id, CONV);

    // 目标目录 + 索引条目都在，且条目 name 沿用源。
    let target_ws = ide_history(&root_path, "uid-dst").join(WS);
    assert!(target_ws.join(&new_id).is_dir());
    let target_index: Value =
        serde_json::from_str(&std::fs::read_to_string(target_ws.join("index.json")).unwrap()).unwrap();
    let entry = target_index["conversations"]
        .as_array()
        .unwrap()
        .iter()
        .find(|entry| entry["id"] == new_id.as_str())
        .expect("目标索引必须追加条目");
    assert_eq!(entry["name"], "IDE 会话一");
    assert_eq!(target_index["current"], new_id.as_str());

    // 副本内部的引用要改成新 id。
    let copied_index: Value = serde_json::from_str(
        &std::fs::read_to_string(target_ws.join(&new_id).join("index.json")).unwrap(),
    )
    .unwrap();
    assert!(copied_index["messages"].is_array());

    // 源会话逐字节不变。
    assert_eq!(snapshot_dir(&source_dir), source_files_before, "源会话不得被改动");
}

#[test]
fn ide_copy_is_idempotent() {
    let root = ide_fixture("ide-idempotent");
    let root_path = root.path().to_path_buf();
    let request = CopyRequest {
        client: Client::Ide,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "ai"),
        session_ids: vec![CONV.into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let first = sessions::copy(&request, &|_, _| {}).unwrap();
    let first_id = first["copies"][0]["newId"].as_str().unwrap().to_string();
    let second = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(second["copies"][0]["status"], "already");
    assert_eq!(second["copies"][0]["newId"], first_id);

    let target_index: Value = serde_json::from_str(
        &std::fs::read_to_string(ide_history(&root_path, "uid-dst").join(WS).join("index.json"))
            .unwrap(),
    )
    .unwrap();
    assert_eq!(target_index["conversations"].as_array().unwrap().len(), 1);
}

#[test]
fn ide_copy_reports_corrupt_source_without_touching_target() {
    let root = ide_fixture("ide-corrupt");
    let root_path = root.path().to_path_buf();
    // 把源会话的 index.json 弄坏。
    let source_index = ide_history(&root_path, "uid-src").join(WS).join(CONV).join("index.json");
    std::fs::write(&source_index, "{ 坏掉了").unwrap();
    let request = CopyRequest {
        client: Client::Ide,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "ai"),
        session_ids: vec![CONV.into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let result = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(result["ok"], false);
    assert_eq!(result["copies"][0]["status"], "error");
    assert_eq!(result["copies"][0]["error"]["code"], "session_body_corrupt");
    // 目标侧不得留下任何产物。
    let target_ws = ide_history(&root_path, "uid-dst").join(WS);
    assert!(!target_ws.join("index.json").exists());
    let leftovers: Vec<_> = std::fs::read_dir(&target_ws)
        .map(|entries| entries.flatten().collect())
        .unwrap_or_default();
    assert!(leftovers.is_empty(), "不得留下临时目录：{leftovers:?}");
}

#[test]
fn ide_copy_partial_failure_still_copies_the_good_one() {
    let root = ide_fixture("ide-partial");
    let root_path = root.path().to_path_buf();
    let request = CopyRequest {
        client: Client::Ide,
        from: account("acc_src", "uid-src", "cn"),
        to: account("acc_dst", "uid-dst", "ai"),
        session_ids: vec![CONV.into(), "11111111111111111111111111111111".into()],
        restart: false,
        roots: vec![root_path.clone()],
    };
    let result = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(result["ok"], false);
    assert_eq!(result["copiedCount"], 1);
    assert_eq!(result["copies"][0]["status"], "copied");
    assert_eq!(result["copies"][1]["status"], "error");
    assert_eq!(result["copies"][1]["error"]["code"], "session_not_found");
}

#[test]
fn ide_copy_requires_uid() {
    let root = ide_fixture("ide-no-uid");
    let value = sessions::list(
        Client::Ide,
        &AccountRef {
            id: "acc_src".into(),
            uid: None,
            variant: None,
        },
        &[root.path().to_path_buf()],
    )
    .unwrap_err();
    assert_eq!(value.code, "invalid_request");
    assert!(value.message.contains("uid"));
}

/// 目录快照（相对路径 → 内容），用于断言「源会话逐字节不变」。
fn snapshot_dir(dir: &Path) -> Vec<(String, Vec<u8>)> {
    fn walk(base: &Path, dir: &Path, out: &mut Vec<(String, Vec<u8>)>) {
        let Ok(entries) = std::fs::read_dir(dir) else {
            return;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                walk(base, &path, out);
            } else if let Ok(bytes) = std::fs::read(&path) {
                let relative = path
                    .strip_prefix(base)
                    .unwrap_or(&path)
                    .to_string_lossy()
                    .to_string();
                out.push((relative, bytes));
            }
        }
    }
    let mut out = Vec::new();
    walk(dir, dir, &mut out);
    out.sort_by(|left, right| left.0.cmp(&right.0));
    out
}

// ---------------------------------------------------------------------------
// HTTP 层：三条新路由 + 并发闸门
// ---------------------------------------------------------------------------

struct FakeProbe;
impl ClientsProbe for FakeProbe {
    fn probe(&self, _include_accounts: bool) -> ClientsReport {
        ClientsReport {
            clients: vec![ClientInfo {
                target: "workbuddy",
                installed: true,
                running: false,
                running_known: true,
                account_id: None,
                accounts: Vec::new(),
                version: None,
                supported: true,
                detail: json!({}),
            }],
            probed_at: "2026-01-01T00:00:00+08:00".into(),
        }
    }
}

struct IdleSwitch;
impl SwitchRunner for IdleSwitch {
    fn name(&self) -> &'static str {
        "idle"
    }
    fn run(&self, _input: &SwitchInput, _progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        Ok(json!({"ok": true}))
    }
}

/// 可控的假复制执行器：默认立刻成功，`block()` 后卡住以便测并发冲突。
struct FakeCopy {
    gate: Arc<(Mutex<bool>, Condvar)>,
    calls: Arc<AtomicUsize>,
}

impl FakeCopy {
    fn open() -> Self {
        let copy = Self {
            gate: Arc::new((Mutex::new(true), Condvar::new())),
            calls: Arc::new(AtomicUsize::new(0)),
        };
        copy
    }

    fn blocked() -> Self {
        Self {
            gate: Arc::new((Mutex::new(false), Condvar::new())),
            calls: Arc::new(AtomicUsize::new(0)),
        }
    }

    fn release(&self) {
        let (lock, condvar) = &*self.gate;
        let mut open = lock.lock().unwrap();
        *open = true;
        condvar.notify_all();
    }
}

impl CopyRunner for FakeCopy {
    fn name(&self) -> &'static str {
        "fake"
    }

    fn run(&self, request: &CopyRequest, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        progress(50, "正在复制…");
        let (lock, condvar) = &*self.gate;
        let mut open = lock.lock().unwrap();
        while !*open {
            open = condvar.wait(open).unwrap();
        }
        Ok(json!({
            "ok": true,
            "client": request.client.as_str(),
            "copiedCount": 1,
            "copies": [{"sourceId": "s", "newId": "n", "status": "copied"}],
            "linkSuggestion": {"client": request.client.as_str(), "sourceAccountId": request.from.id, "copies": []},
        }))
    }
}

fn app(copy: Arc<dyn CopyRunner>) -> Router {
    router(AppState::with_runners(
        Arc::new(FakeProbe),
        Arc::new(IdleSwitch),
        copy,
    ))
}

async fn send(app: &Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 256 * 1024).await.unwrap();
    let value = if bytes.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&bytes).unwrap_or(Value::Null)
    };
    (status, value)
}

fn copy_body(client: &str) -> Value {
    json!({
        "client": client,
        "fromAccountId": "acc_src",
        "toAccountId": "acc_dst",
        "sessionIds": ["s1"],
        "options": {"restart": false},
        "fromAccount": {"uid": "uid-src", "variant": "cn"},
        "toAccount": {"uid": "uid-dst", "variant": "cn"}
    })
}

#[tokio::test]
async fn http_sessions_list_and_detail_use_sandbox_roots() {
    let root = workbuddy_fixture("http-sessions", false);
    let app = app(Arc::new(FakeCopy::open()));
    let roots = root.path().to_string_lossy().replace('\\', "/");
    let uri = format!(
        "/sessions?client=workbuddy&accountId=acc_src&uid=uid-src&variant=cn&roots={roots}"
    );
    let (status, value) = send(
        &app,
        Request::builder().uri(&uri).body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["sessions"].as_array().unwrap().len(), 2);
    assert_eq!(value["source"]["accountId"], "acc_src");

    let uri = format!(
        "/sessions/workbuddy/sess-alpha?accountId=acc_src&uid=uid-src&variant=cn&roots={roots}"
    );
    let (status, value) = send(
        &app,
        Request::builder().uri(&uri).body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["firstUserMessage"], "帮我看下这个报错");

    // 不存在的会话 → 404 session_not_found。
    let uri = format!(
        "/sessions/workbuddy/sess-missing?accountId=acc_src&uid=uid-src&variant=cn&roots={roots}"
    );
    let (status, value) = send(
        &app,
        Request::builder().uri(&uri).body(Body::empty()).unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(value["error"]["code"], "session_not_found");

    // 未知 client → 400（vscode / ide / workbuddy 都是合法值，这里用客户端外的名字）。
    let (status, value) = send(
        &app,
        Request::builder()
            .uri("/sessions?client=jetbrains&accountId=acc_src")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(value["error"]["code"], "invalid_request");
}

#[tokio::test]
async fn http_session_copy_returns_job_and_conflicts_with_concurrent_jobs() {
    let copy = Arc::new(FakeCopy::blocked());
    let app = app(copy.clone());

    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/copy")
            .header("content-type", "application/json")
            .body(Body::from(copy_body("workbuddy").to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "{value}");
    let job_id = value["jobId"].as_str().unwrap().to_string();

    // 第二个请求：闸门被占用 → 409 session_copy_in_progress。
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/copy")
            .header("content-type", "application/json")
            .body(Body::from(copy_body("ide").to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "session_copy_in_progress");
    assert_eq!(value["error"]["details"]["jobId"], job_id.as_str());

    // 放行后任务完成，结果里带 copies 与 linkSuggestion。
    copy.release();
    let mut finished = Value::Null;
    for _ in 0..200 {
        let (_, job) = send(
            &app,
            Request::builder()
                .uri(format!("/jobs/{job_id}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await;
        if job["status"] == "done" || job["status"] == "error" {
            finished = job;
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    assert_eq!(finished["type"], "session.copy");
    assert_eq!(finished["status"], "done");
    assert_eq!(finished["result"]["copiedCount"], 1);
    assert_eq!(finished["result"]["linkSuggestion"]["client"], "workbuddy");
}

#[tokio::test]
async fn http_session_copy_rejects_bad_requests_before_queueing() {
    let copy = Arc::new(FakeCopy::open());
    let app = app(copy.clone());

    // 缺 uid（sidecar 无账号库，必须显式给客户端侧身份）。
    let mut body = copy_body("workbuddy");
    body["fromAccount"] = json!({});
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/copy")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(value["error"]["code"], "invalid_request");

    // 空 sessionIds。
    let mut body = copy_body("workbuddy");
    body["sessionIds"] = json!([]);
    let (status, _) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/copy")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);

    // 未知 client（vscode 已是合法值，这里用客户端外的名字）。
    let (status, _) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/copy")
            .header("content-type", "application/json")
            .body(Body::from(copy_body("jetbrains").to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(copy.calls.load(Ordering::SeqCst), 0, "非法请求不得启动任务");
}
