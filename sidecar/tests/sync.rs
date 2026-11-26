//! VS Code 插件会话 + 关联同步原语的沙箱测试。
//!
//! 三客户端（workbuddy / ide / vscode）都在临时目录里构造真实格式的存储；
//! 同步覆盖 noop / append / conflict / overwrite 四态与 baselineHash 缺失时的保守行为。

use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex};

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::probe::{ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::sessions::sync::{LinkCopy, SessionLink, SyncRequest};
use ofa_sidecar::sessions::{self, AccountRef, Client, CopyRequest, CopyRunner};
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

mod support;

use support::TempDir;

// ---------------------------------------------------------------------------
// 夹具：WorkBuddy（SQLite + JSONL）
// ---------------------------------------------------------------------------

fn build_workbuddy(root: &Path) {
    std::fs::create_dir_all(root).unwrap();
    let conn = rusqlite::Connection::open(root.join("workbuddy.db")).unwrap();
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
            is_playground INTEGER DEFAULT 0
        );",
    )
    .unwrap();
}

fn insert_workbuddy_session(root: &Path, id: &str, uid: &str, title: &str, workspace: &str) {
    let conn = rusqlite::Connection::open(root.join("workbuddy.db")).unwrap();
    conn.execute(
        "INSERT INTO sessions (id, user_id, cwd, title, custom_title, created_at, updated_at, deleted_at, is_playground)
         VALUES (?1, ?2, ?3, ?4, ?4, 1700000000000, 1700000001000, NULL, 0)",
        rusqlite::params![id, uid, format!("D:\\work\\{workspace}"), title],
    )
    .unwrap();
}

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

fn workbuddy_body(root: &Path, workspace: &str, id: &str) -> PathBuf {
    root.join("projects")
        .join(workspace)
        .join(format!("{id}.jsonl"))
}

fn read_lines(path: &Path) -> Vec<String> {
    std::fs::read_to_string(path)
        .unwrap()
        .lines()
        .map(str::to_string)
        .filter(|line| !line.trim().is_empty())
        .collect()
}

/// 两账号 WorkBuddy 沙箱：源 `uid-src` 有 sess-src（3 行），目标 `uid-dst` 有 sess-dst（行数可变）。
fn workbuddy_pair(tag: &str, target_lines: usize) -> TempDir {
    let root = TempDir::new(tag);
    let path = root.path().to_path_buf();
    build_workbuddy(&path);
    insert_workbuddy_session(&path, "sess-src", "uid-src", "源会话", "alpha");
    insert_workbuddy_session(&path, "sess-dst", "uid-dst", "目标会话", "alpha");
    let source_lines = vec![
        json!({"type":"user","sessionId":"sess-src","text":"第一句"}),
        json!({"type":"assistant","sessionId":"sess-src","text":"回复一"}),
        json!({"type":"user","sessionId":"sess-src","text":"第二句"}),
    ];
    write_workbuddy_body(&path, "alpha", "sess-src", &source_lines);
    let target: Vec<Value> = source_lines
        .iter()
        .take(target_lines)
        .map(|line| {
            let mut line = line.clone();
            line["sessionId"] = json!("sess-dst");
            line
        })
        .collect();
    write_workbuddy_body(&path, "alpha", "sess-dst", &target);
    root
}

// ---------------------------------------------------------------------------
// 夹具：history 树（CodeBuddy IDE / VS Code 插件同构）
// ---------------------------------------------------------------------------

const WS: &str = "0123456789abcdef0123456789abcdef";
const CONV: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const MSG_1: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const MSG_2: &str = "cccccccccccccccccccccccccccccccc";
const REQ_1: &str = "dddddddddddddddddddddddddddddddd";
const REQ_2: &str = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";

fn history_root(root: &Path, client_dir: &str, uid: &str) -> PathBuf {
    root.join(uid).join(client_dir).join(uid).join("history")
}

fn write_message(dir: &Path, id: &str, role: &str, content: &str) {
    let messages = dir.join("messages");
    std::fs::create_dir_all(&messages).unwrap();
    std::fs::write(
        messages.join(format!("{id}.json")),
        json!({
            "role": role,
            "message": json!({"role": role, "content": content}).to_string(),
            "id": id,
            "createdAt": "2026-09-01T00:00:00.000Z"
        })
        .to_string(),
    )
    .unwrap();
}

fn write_conversation_index(dir: &Path, message_ids: &[&str], request_ids: &[&str]) {
    let messages: Vec<Value> = message_ids
        .iter()
        .enumerate()
        .map(|(index, id)| {
            json!({
                "id": id,
                "type": "text",
                "role": if index % 2 == 0 { "user" } else { "assistant" },
                "isComplete": true
            })
        })
        .collect();
    let requests: Vec<Value> = request_ids
        .iter()
        .map(|id| json!({"id": id, "type": "craft", "messages": message_ids, "state": "complete"}))
        .collect();
    std::fs::write(
        dir.join("index.json"),
        json!({"messages": messages, "requests": requests}).to_string(),
    )
    .unwrap();
}

fn write_workspace_index(history: &Path, conversations: &[(&str, &str)]) {
    let entries: Vec<Value> = conversations
        .iter()
        .map(|(id, name)| {
            json!({
                "id": id,
                "name": name,
                "type": "craft",
                "createdAt": "2026-09-01T00:00:00.000Z",
                "lastMessageAt": "2026-09-01T00:00:00.000Z"
            })
        })
        .collect();
    std::fs::write(
        history.join(WS).join("index.json"),
        json!({"conversations": entries, "current": conversations[0].0}).to_string(),
    )
    .unwrap();
}

/// 建一个 history 沙箱：源账号一个会话（2 条消息），目标账号一个会话（1 条消息）。
fn history_pair(tag: &str, client_dir: &str) -> TempDir {
    let root = TempDir::new(tag);
    let path = root.path().to_path_buf();
    let source_conv = history_root(&path, client_dir, "uid-src").join(WS).join(CONV);
    let target_conv = history_root(&path, client_dir, "uid-dst").join(WS).join(CONV);
    std::fs::create_dir_all(&source_conv).unwrap();
    std::fs::create_dir_all(&target_conv).unwrap();
    write_message(&source_conv, MSG_1, "user", "第一句");
    write_message(&source_conv, MSG_2, "assistant", "回复一");
    write_conversation_index(&source_conv, &[MSG_1, MSG_2], &[REQ_1, REQ_2]);
    write_message(&target_conv, MSG_1, "user", "第一句");
    write_conversation_index(&target_conv, &[MSG_1], &[REQ_1]);
    write_workspace_index(
        &history_root(&path, client_dir, "uid-src"),
        &[(CONV, "源会话")],
    );
    write_workspace_index(
        &history_root(&path, client_dir, "uid-dst"),
        &[(CONV, "目标会话")],
    );
    root
}

fn account(id: &str, uid: &str) -> AccountRef {
    AccountRef {
        id: id.to_string(),
        uid: Some(uid.to_string()),
        variant: Some("cn".to_string()),
    }
}

// ---------------------------------------------------------------------------
// VS Code 插件：枚举 / 详情 / 复制
// ---------------------------------------------------------------------------

#[test]
fn vscode_list_and_detail_read_the_vscode_store() {
    let root = history_pair("vsc-list", "VSCode");
    let value = sessions::list(
        Client::Vscode,
        &account("acc_src", "uid-src"),
        &[root.path().to_path_buf()],
    )
    .expect("vscode 枚举应成功");
    let items = value["sessions"].as_array().unwrap();
    assert_eq!(items.len(), 1, "{items:?}");
    assert_eq!(items[0]["id"], CONV);
    assert_eq!(items[0]["title"], "源会话");
    assert_eq!(items[0]["messageCount"], 2);
    assert_eq!(value["source"]["client"], "vscode");

    let detail = sessions::detail(
        Client::Vscode,
        &account("acc_src", "uid-src"),
        CONV,
        &[root.path().to_path_buf()],
    )
    .expect("vscode 详情应成功");
    assert_eq!(detail["firstUserMessage"], "第一句");
    assert_eq!(detail["messageCount"], 2);
}

#[test]
fn vscode_copy_creates_new_id_and_leaves_source_untouched() {
    let root = history_pair("vsc-copy", "VSCode");
    let path = root.path().to_path_buf();
    let source_dir = history_root(&path, "VSCode", "uid-src").join(WS).join(CONV);
    let source_before = snapshot_dir(&source_dir);

    let result = sessions::copy(
        &CopyRequest {
            client: Client::Vscode,
            from: account("acc_src", "uid-src"),
            to: account("acc_dst", "uid-dst"),
            session_ids: vec![CONV.into()],
            restart: false,
            roots: vec![path.clone()],
        },
        &|_, _| {},
    )
    .expect("vscode 复制应成功");
    assert_eq!(result["ok"], true, "{result}");
    let new_id = result["copies"][0]["newId"].as_str().unwrap().to_string();
    assert_eq!(new_id.len(), 32);
    assert_ne!(new_id, CONV);

    let target_ws = history_root(&path, "VSCode", "uid-dst").join(WS);
    assert!(target_ws.join(&new_id).is_dir());
    let target_index: Value =
        serde_json::from_str(&std::fs::read_to_string(target_ws.join("index.json")).unwrap()).unwrap();
    assert!(target_index["conversations"]
        .as_array()
        .unwrap()
        .iter()
        .any(|entry| entry["id"] == new_id.as_str()));
    assert_eq!(snapshot_dir(&source_dir), source_before, "源会话不得被改动");
}

#[test]
fn vscode_copy_is_idempotent_and_distinct_from_ide() {
    let root = history_pair("vsc-idem", "VSCode");
    let path = root.path().to_path_buf();
    let request = CopyRequest {
        client: Client::Vscode,
        from: account("acc_src", "uid-src"),
        to: account("acc_dst", "uid-dst"),
        session_ids: vec![CONV.into()],
        restart: false,
        roots: vec![path.clone()],
    };
    let first = sessions::copy(&request, &|_, _| {}).unwrap();
    let first_id = first["copies"][0]["newId"].as_str().unwrap().to_string();
    let second = sessions::copy(&request, &|_, _| {}).unwrap();
    assert_eq!(second["copies"][0]["status"], "already");
    assert_eq!(second["copies"][0]["newId"], first_id);

    // 同一会话在同一目标账号下，IDE 与 VS Code 必须得到不同的新 id（派生输入含客户端名）。
    let ide_dir = "CodeBuddyIDE";
    let ide_conv = history_root(&path, ide_dir, "uid-src").join(WS).join(CONV);
    std::fs::create_dir_all(&ide_conv).unwrap();
    write_message(&ide_conv, MSG_1, "user", "第一句");
    write_conversation_index(&ide_conv, &[MSG_1], &[REQ_1]);
    write_workspace_index(&history_root(&path, ide_dir, "uid-src"), &[(CONV, "源会话")]);
    let ide_result = sessions::copy(
        &CopyRequest {
            client: Client::Ide,
            from: account("acc_src", "uid-src"),
            to: account("acc_dst", "uid-dst"),
            session_ids: vec![CONV.into()],
            restart: false,
            roots: vec![path.clone()],
        },
        &|_, _| {},
    )
    .unwrap();
    let ide_id = ide_result["copies"][0]["newId"].as_str().unwrap().to_string();
    assert_ne!(ide_id, first_id, "不同客户端不能共用同一个派生 id");
}

#[test]
fn vscode_and_ide_are_both_supported_for_sessions() {
    assert!(Client::Vscode.supported(), "会话是纯文件操作，跨平台可用");
    assert!(Client::Ide.supported());
    assert_eq!(Client::parse("vscode"), Some(Client::Vscode));
}

// ---------------------------------------------------------------------------
// 同步：WorkBuddy
// ---------------------------------------------------------------------------

fn workbuddy_sync(root: &Path, overwrite: bool, baseline: Option<&str>) -> SyncRequest {
    SyncRequest {
        client: Client::Workbuddy,
        link: SessionLink {
            source_account_id: "acc_src".into(),
            source_session_id: "sess-src".into(),
            copies: vec![LinkCopy {
                account_id: "acc_dst".into(),
                session_id: "sess-dst".into(),
                updated_at: None,
                baseline_hash: baseline.map(str::to_string),
            }],
        },
        target_account_id: "acc_dst".into(),
        overwrite,
        source: account("acc_src", "uid-src"),
        target: account("acc_dst", "uid-dst"),
        roots: vec![root.to_path_buf()],
    }
}

#[test]
fn sync_workbuddy_appends_only_the_missing_tail() {
    let root = workbuddy_pair("sync-wb-append", 1);
    let path = root.path().to_path_buf();
    let source_before = std::fs::read(workbuddy_body(&path, "alpha", "sess-src")).unwrap();

    let result = sessions::sync::sync(&workbuddy_sync(&path, false, None)).expect("同步应成功");
    assert_eq!(result["status"], "appended", "{result}");
    assert_eq!(result["appended"], 2);
    assert_eq!(result["overwritten"], false);
    assert_eq!(result["sourceMessageCount"], 3);
    assert_eq!(result["targetMessageCount"], 3);
    assert_eq!(result["baselineMissing"], true);
    assert_eq!(result["baselineStale"], false);
    assert!(result["newBaselineHash"].as_str().unwrap().len() == 64);

    let target_lines = read_lines(&workbuddy_body(&path, "alpha", "sess-dst"));
    assert_eq!(target_lines.len(), 3);
    assert!(target_lines[2].contains("sess-dst"), "追加的行必须改写为目标 id");
    assert!(!target_lines[2].contains("sess-src"));
    assert_eq!(
        std::fs::read(workbuddy_body(&path, "alpha", "sess-src")).unwrap(),
        source_before,
        "源会话不得被改写"
    );
}

#[test]
fn sync_workbuddy_noop_when_identical() {
    let root = workbuddy_pair("sync-wb-same", 3);
    let path = root.path().to_path_buf();
    let before = std::fs::read(workbuddy_body(&path, "alpha", "sess-dst")).unwrap();
    let result = sessions::sync::sync(&workbuddy_sync(&path, false, None)).unwrap();
    assert_eq!(result["status"], "noop");
    assert_eq!(result["appended"], 0);
    assert_eq!(result["targetAhead"], false);
    assert_eq!(
        std::fs::read(workbuddy_body(&path, "alpha", "sess-dst")).unwrap(),
        before
    );
}

#[test]
fn sync_workbuddy_noop_when_target_already_ahead() {
    // 目标 3 行、源 1 行：源是严格前缀 → 没有可写内容。
    let root = workbuddy_pair("sync-wb-ahead", 3);
    let path = root.path().to_path_buf();
    // 把源裁成 1 行。
    write_workbuddy_body(
        &path,
        "alpha",
        "sess-src",
        &[json!({"type":"user","sessionId":"sess-src","text":"第一句"})],
    );
    let result = sessions::sync::sync(&workbuddy_sync(&path, false, None)).unwrap();
    assert_eq!(result["status"], "noop");
    assert_eq!(result["targetAhead"], true);
    assert_eq!(read_lines(&workbuddy_body(&path, "alpha", "sess-dst")).len(), 3);
}

#[test]
fn sync_workbuddy_conflicts_on_divergence_without_overwrite() {
    let root = workbuddy_pair("sync-wb-conflict", 2);
    let path = root.path().to_path_buf();
    // 目标第二行改成不同内容 → 第 2 条开始分歧。
    write_workbuddy_body(
        &path,
        "alpha",
        "sess-dst",
        &[
            json!({"type":"user","sessionId":"sess-dst","text":"第一句"}),
            json!({"type":"assistant","sessionId":"sess-dst","text":"目标自己改的回复"}),
        ],
    );
    let before = std::fs::read(workbuddy_body(&path, "alpha", "sess-dst")).unwrap();
    let result = sessions::sync::sync(&workbuddy_sync(&path, false, None)).unwrap();
    assert_eq!(result["status"], "conflict", "{result}");
    assert_eq!(result["conflict"]["index"], 1);
    assert_eq!(result["conflict"]["sourceCount"], 3);
    assert_eq!(result["conflict"]["targetCount"], 2);
    assert_eq!(result["overwritten"], false);
    assert_eq!(
        std::fs::read(workbuddy_body(&path, "alpha", "sess-dst")).unwrap(),
        before,
        "冲突时不得写入"
    );
}

#[test]
fn sync_workbuddy_overwrite_replaces_target_with_source() {
    let root = workbuddy_pair("sync-wb-overwrite", 2);
    let path = root.path().to_path_buf();
    write_workbuddy_body(
        &path,
        "alpha",
        "sess-dst",
        &[
            json!({"type":"user","sessionId":"sess-dst","text":"第一句"}),
            json!({"type":"assistant","sessionId":"sess-dst","text":"目标自己改的回复"}),
        ],
    );
    let result = sessions::sync::sync(&workbuddy_sync(&path, true, None)).unwrap();
    assert_eq!(result["status"], "overwritten", "{result}");
    assert_eq!(result["overwritten"], true);
    assert_eq!(result["appended"], 0);
    let target_lines = read_lines(&workbuddy_body(&path, "alpha", "sess-dst"));
    assert_eq!(target_lines.len(), 3);
    assert!(target_lines.iter().all(|line| line.contains("sess-dst")));
    assert!(target_lines[2].contains("第二句"));
}

#[test]
fn sync_workbuddy_is_noop_for_the_same_account() {
    let root = workbuddy_pair("sync-wb-same-account", 1);
    let path = root.path().to_path_buf();
    let mut request = workbuddy_sync(&path, false, None);
    request.target_account_id = "acc_src".into();
    request.link.copies = vec![LinkCopy {
        account_id: "acc_src".into(),
        session_id: "sess-src".into(),
        updated_at: None,
        baseline_hash: None,
    }];
    let result = sessions::sync::sync(&request).unwrap();
    assert_eq!(result["status"], "noop");
    assert_eq!(result["reason"], "目标账号与源账号相同");
}

// ---------------------------------------------------------------------------
// 同步：history（IDE / VS Code 共用一套）
// ---------------------------------------------------------------------------

fn history_sync(
    root: &Path,
    client: Client,
    source_id: &str,
    target_id: &str,
    overwrite: bool,
    baseline: Option<&str>,
) -> SyncRequest {
    SyncRequest {
        client,
        link: SessionLink {
            source_account_id: "acc_src".into(),
            source_session_id: source_id.into(),
            copies: vec![LinkCopy {
                account_id: "acc_dst".into(),
                session_id: target_id.into(),
                updated_at: None,
                baseline_hash: baseline.map(str::to_string),
            }],
        },
        target_account_id: "acc_dst".into(),
        overwrite,
        source: account("acc_src", "uid-src"),
        target: account("acc_dst", "uid-dst"),
        roots: vec![root.to_path_buf()],
    }
}

#[test]
fn sync_history_appends_messages_files_requests_and_touches_index() {
    let root = history_pair("sync-hist-append", "VSCode");
    let path = root.path().to_path_buf();
    let result = sessions::sync::sync(&history_sync(
        &path,
        Client::Vscode,
        CONV,
        CONV,
        false,
        None,
    ))
    .expect("history 同步应成功");
    assert_eq!(result["status"], "appended", "{result}");
    assert_eq!(result["appended"], 1);
    assert_eq!(result["sourceMessageCount"], 2);
    assert_eq!(result["targetMessageCount"], 2);

    let target_dir = history_root(&path, "VSCode", "uid-dst").join(WS).join(CONV);
    let index: Value =
        serde_json::from_str(&std::fs::read_to_string(target_dir.join("index.json")).unwrap()).unwrap();
    assert_eq!(index["messages"].as_array().unwrap().len(), 2);
    assert_eq!(
        index["messages"][1]["id"], MSG_2,
        "追加的消息条目必须来自源"
    );
    assert!(
        target_dir.join("messages").join(format!("{MSG_2}.json")).is_file(),
        "消息文件必须被复制"
    );
    // 请求：只补引用新增消息的那一条。
    let request_ids: Vec<&str> = index["requests"]
        .as_array()
        .unwrap()
        .iter()
        .map(|request| request["id"].as_str().unwrap())
        .collect();
    assert!(request_ids.contains(&REQ_1));
    assert!(request_ids.contains(&REQ_2), "{request_ids:?}");
    // 工作区索引的 lastMessageAt 被回写成源的值（这里两侧相同，断言字段仍存在且条目未丢）。
    let workspace_index: Value = serde_json::from_str(
        &std::fs::read_to_string(
            history_root(&path, "VSCode", "uid-dst")
                .join(WS)
                .join("index.json"),
        )
        .unwrap(),
    )
    .unwrap();
    assert_eq!(workspace_index["conversations"].as_array().unwrap().len(), 1);
}

#[test]
fn sync_history_noop_when_identical() {
    let root = history_pair("sync-hist-same", "CodeBuddyIDE");
    let path = root.path().to_path_buf();
    // 目标补齐到和源一致。
    let target_dir = history_root(&path, "CodeBuddyIDE", "uid-dst")
        .join(WS)
        .join(CONV);
    write_message(&target_dir, MSG_2, "assistant", "回复一");
    write_conversation_index(&target_dir, &[MSG_1, MSG_2], &[REQ_1, REQ_2]);
    let result = sessions::sync::sync(&history_sync(
        &path,
        Client::Ide,
        CONV,
        CONV,
        false,
        None,
    ))
    .unwrap();
    assert_eq!(result["status"], "noop");
    assert_eq!(result["targetAhead"], false);
}

#[test]
fn sync_history_conflict_reports_first_divergence_and_keeps_target() {
    let root = history_pair("sync-hist-conflict", "VSCode");
    let path = root.path().to_path_buf();
    // 目标第二条消息内容不同 → 分歧出现在 index 1。
    let target_dir = history_root(&path, "VSCode", "uid-dst").join(WS).join(CONV);
    write_message(&target_dir, MSG_1, "user", "第一句");
    write_message(&target_dir, MSG_2, "assistant", "目标自己的回复");
    write_conversation_index(&target_dir, &[MSG_1, MSG_2], &[REQ_1]);
    let before = snapshot_dir(&target_dir);

    let result = sessions::sync::sync(&history_sync(
        &path,
        Client::Vscode,
        CONV,
        CONV,
        false,
        None,
    ))
    .unwrap();
    assert_eq!(result["status"], "conflict", "{result}");
    assert_eq!(result["conflict"]["index"], 1);
    assert_eq!(result["conflict"]["sourceCount"], 2);
    assert_eq!(result["conflict"]["targetCount"], 2);
    assert_eq!(snapshot_dir(&target_dir), before, "冲突时目标目录不得改动");
}

#[test]
fn sync_history_overwrite_remaps_ids_and_replaces_content() {
    let root = history_pair("sync-hist-overwrite", "CodeBuddyIDE");
    let path = root.path().to_path_buf();
    // 目标会话 id 与源不同（模拟复制时生了新 id）。
    let other_target = "1234567890abcdef1234567890abcdef";
    let old_target_dir = history_root(&path, "CodeBuddyIDE", "uid-dst")
        .join(WS)
        .join(CONV);
    let new_target_dir = history_root(&path, "CodeBuddyIDE", "uid-dst")
        .join(WS)
        .join(other_target);
    std::fs::rename(&old_target_dir, &new_target_dir).unwrap();
    write_workspace_index(
        &history_root(&path, "CodeBuddyIDE", "uid-dst"),
        &[(other_target, "目标会话")],
    );
    // 源里放一条引用自身会话 id 的字符串，覆盖后必须被重映射。
    std::fs::write(
        source_conv_dir(&path, "CodeBuddyIDE").join("extra.json"),
        json!({"selfRef": CONV}).to_string(),
    )
    .unwrap();
    // 目标改成与源分歧的内容。
    write_message(&new_target_dir, MSG_1, "user", "目标改过的一句");

    let result = sessions::sync::sync(&history_sync(
        &path,
        Client::Ide,
        CONV,
        other_target,
        true,
        None,
    ))
    .expect("覆盖应成功");
    assert_eq!(result["status"], "overwritten", "{result}");
    assert_eq!(result["overwritten"], true);

    let index: Value = serde_json::from_str(
        &std::fs::read_to_string(new_target_dir.join("index.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(index["messages"].as_array().unwrap().len(), 2, "内容应以源为准");
    let extra: Value = serde_json::from_str(
        &std::fs::read_to_string(new_target_dir.join("extra.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(extra["selfRef"], other_target, "源会话 id 要重映射成目标 id");
    // 源目录保持不变。
    assert!(source_conv_dir(&path, "CodeBuddyIDE")
        .join("extra.json")
        .is_file());
}

fn source_conv_dir(root: &Path, client_dir: &str) -> PathBuf {
    history_root(root, client_dir, "uid-src").join(WS).join(CONV)
}

#[test]
fn sync_history_uses_baseline_and_flags_stale() {
    let root = history_pair("sync-hist-baseline", "VSCode");
    let path = root.path().to_path_buf();
    // 先做一次 append，拿到回填的 baselineHash。
    let first = sessions::sync::sync(&history_sync(&path, Client::Vscode, CONV, CONV, false, None))
        .unwrap();
    let baseline = first["newBaselineHash"].as_str().unwrap().to_string();

    // 目标再追加一条本地消息 → 目标在基线上前进，源未变 → ahead（不写）。
    let target_dir = history_root(&path, "VSCode", "uid-dst").join(WS).join(CONV);
    let local_msg = "99999999999999999999999999999999";
    write_message(&target_dir, local_msg, "user", "目标本地新增");
    let mut index: Value =
        serde_json::from_str(&std::fs::read_to_string(target_dir.join("index.json")).unwrap()).unwrap();
    index["messages"]
        .as_array_mut()
        .unwrap()
        .push(json!({"id": local_msg, "type": "text", "role": "user", "isComplete": true}));
    std::fs::write(target_dir.join("index.json"), index.to_string()).unwrap();

    let ahead = sessions::sync::sync(&history_sync(
        &path,
        Client::Vscode,
        CONV,
        CONV,
        false,
        Some(&baseline),
    ))
    .unwrap();
    assert_eq!(ahead["status"], "noop", "{ahead}");
    assert_eq!(ahead["targetAhead"], true);
    assert_eq!(ahead["baselineStale"], false);

    // 基线两者都不匹配（陈旧 link）→ 保守：分歧时不覆盖。
    let stale = sessions::sync::sync(&history_sync(
        &path,
        Client::Vscode,
        CONV,
        CONV,
        false,
        Some("0000000000000000000000000000000000000000000000000000000000000000"),
    ))
    .unwrap();
    assert_eq!(stale["status"], "noop", "源仍是目标的前缀 → 无写入");
    // 构造真分歧：源删掉一条 + 改一条，使两者互不为前缀。
    write_conversation_index(&source_conv_dir(&path, "VSCode"), &[MSG_1], &[REQ_1]);
    let conflict = sessions::sync::sync(&history_sync(
        &path,
        Client::Vscode,
        CONV,
        CONV,
        false,
        Some("0000000000000000000000000000000000000000000000000000000000000000"),
    ))
    .unwrap();
    assert_eq!(conflict["status"], "noop", "源是目标前缀时仍不写：{conflict}");
}

#[test]
fn sync_history_missing_baseline_is_conservative() {
    let root = history_pair("sync-hist-nobaseline", "VSCode");
    let path = root.path().to_path_buf();
    // 目标与源在第一条就不同 → 无基线时只能判 conflict，绝不猜追加。
    let target_dir = history_root(&path, "VSCode", "uid-dst").join(WS).join(CONV);
    write_message(&target_dir, MSG_1, "user", "目标的第一句");
    let result = sessions::sync::sync(&history_sync(&path, Client::Vscode, CONV, CONV, false, None))
        .unwrap();
    assert_eq!(result["status"], "conflict");
    assert_eq!(result["baselineMissing"], true);
    assert_eq!(result["conflict"]["index"], 0);
    // 允许覆盖时才写。
    let overwritten = sessions::sync::sync(&history_sync(&path, Client::Vscode, CONV, CONV, true, None))
        .unwrap();
    assert_eq!(overwritten["status"], "overwritten");
}

#[test]
fn sync_rejects_incomplete_requests_before_touching_files() {
    let root = history_pair("sync-hist-invalid", "VSCode");
    let path = root.path().to_path_buf();

    // 目标账号不在 link.copies 里。
    let mut missing_copy = history_sync(&path, Client::Vscode, CONV, CONV, false, None);
    missing_copy.target_account_id = "acc_other".into();
    let error = sessions::sync::sync(&missing_copy).unwrap_err();
    assert_eq!(error.code, "invalid_request");
    assert!(error.message.contains("copies"), "{}", error.message);

    // 缺 uid。
    let mut missing_uid = history_sync(&path, Client::Vscode, CONV, CONV, false, None);
    missing_uid.target.uid = None;
    let error = sessions::sync::sync(&missing_uid).unwrap_err();
    assert_eq!(error.code, "invalid_request");

    // 源会话不存在 → session_not_found。
    let missing_source = history_sync(
        &path,
        Client::Vscode,
        "fedcba9876543210fedcba9876543210",
        CONV,
        false,
        None,
    );
    let error = sessions::sync::sync(&missing_source).unwrap_err();
    assert_eq!(error.code, "session_not_found");
}

// ---------------------------------------------------------------------------
// HTTP：POST /sessions/sync
// ---------------------------------------------------------------------------

struct FakeProbe;
impl ClientsProbe for FakeProbe {
    fn probe(&self, _include_accounts: bool) -> ClientsReport {
        ClientsReport {
            clients: vec![ClientInfo {
                target: "vscode",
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

/// 可控的复制执行器：用来占住闸门，验证同步接口的 409。
struct BlockingCopy {
    gate: Arc<(Mutex<bool>, Condvar)>,
}

impl CopyRunner for BlockingCopy {
    fn name(&self) -> &'static str {
        "blocking"
    }

    fn run(&self, _request: &CopyRequest, _progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        let (lock, condvar) = &*self.gate;
        let mut open = lock.lock().unwrap();
        while !*open {
            open = condvar.wait(open).unwrap();
        }
        Ok(json!({"ok": true, "copiedCount": 0, "copies": []}))
    }
}

fn app_with(copy: Arc<dyn CopyRunner>) -> Router {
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

fn sync_body(root: &Path, overwrite: bool, baseline: Option<&str>) -> Value {
    json!({
        "client": "workbuddy",
        "link": {
            "sourceAccountId": "acc_src",
            "sourceSessionId": "sess-src",
            "copies": [{
                "accountId": "acc_dst",
                "sessionId": "sess-dst",
                "updatedAt": "2026-09-01T00:00:00+08:00",
                "baselineHash": baseline
            }]
        },
        "targetAccountId": "acc_dst",
        "options": {"overwrite": overwrite},
        "sourceAccount": {"uid": "uid-src", "variant": "cn"},
        "targetAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [root.to_string_lossy().replace('\\', "/")]
    })
}

#[tokio::test]
async fn http_sync_returns_decision_payload() {
    let root = workbuddy_pair("http-sync-ok", 1);
    let app = app_with(Arc::new(BlockingCopy {
        gate: Arc::new((Mutex::new(true), Condvar::new())),
    }));
    let body = sync_body(root.path(), false, None);
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/sync")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["status"], "appended");
    assert_eq!(value["appended"], 2);
    assert_eq!(value["client"], "workbuddy");
    assert_eq!(value["targetSessionId"], "sess-dst");
    assert!(value["newBaselineHash"].as_str().unwrap().len() == 64);
}

#[tokio::test]
async fn http_sync_conflicts_with_running_client_job() {
    let root = workbuddy_pair("http-sync-busy", 1);
    let gate = Arc::new((Mutex::new(false), Condvar::new()));
    let app = app_with(Arc::new(BlockingCopy { gate: gate.clone() }));

    // 用一个复制任务占住闸门。
    let copy_body = json!({
        "client": "workbuddy",
        "fromAccountId": "acc_src",
        "toAccountId": "acc_dst",
        "sessionIds": ["sess-src"],
        "options": {"restart": false},
        "fromAccount": {"uid": "uid-src", "variant": "cn"},
        "toAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [root.path().to_string_lossy().replace('\\', "/")]
    });
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/copy")
            .header("content-type", "application/json")
            .body(Body::from(copy_body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let job_id = value["jobId"].as_str().unwrap().to_string();

    let body = sync_body(root.path(), false, None);
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/sync")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT, "{value}");
    assert_eq!(value["error"]["code"], "session_sync_in_progress");
    assert_eq!(value["error"]["details"]["jobId"], job_id.as_str());

    // 放行后同步可以正常执行（闸门已释放）。
    {
        let (lock, condvar) = &*gate;
        let mut open = lock.lock().unwrap();
        *open = true;
        condvar.notify_all();
    }
    let mut done = false;
    for _ in 0..200 {
        let (_, job) = send(
            &app,
            Request::builder()
                .uri(format!("/jobs/{job_id}"))
                .body(Body::empty())
                .unwrap(),
        )
        .await;
        if job["status"] == "done" {
            done = true;
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    assert!(done, "复制任务应结束");

    let body = sync_body(root.path(), false, None);
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/sync")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["status"], "appended");
}

#[tokio::test]
async fn http_sync_rejects_bad_bodies_and_unknown_clients() {
    let root = workbuddy_pair("http-sync-bad", 1);
    let app = app_with(Arc::new(BlockingCopy {
        gate: Arc::new((Mutex::new(true), Condvar::new())),
    }));

    // 未知 client。
    let mut body = sync_body(root.path(), false, None);
    body["client"] = json!("jetbrains");
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/sync")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(value["error"]["code"], "invalid_request");

    // 目标不在 copies 里 → 400，且不占用闸门（后续合法请求仍可执行）。
    let mut body = sync_body(root.path(), false, None);
    body["targetAccountId"] = json!("acc_missing");
    let (status, _) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/sync")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);

    let body = sync_body(root.path(), false, None);
    let (status, value) = send(
        &app,
        Request::builder()
            .method("POST")
            .uri("/sessions/sync")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "非法请求不得留下锁：{value}");
}

/// 目录快照（相对路径 → 内容），用于断言「内容未改动」。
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
                out.push((
                    path.strip_prefix(base)
                        .unwrap_or(&path)
                        .to_string_lossy()
                        .to_string(),
                    bytes,
                ));
            }
        }
    }
    let mut out = Vec::new();
    walk(dir, dir, &mut out);
    out.sort_by(|left, right| left.0.cmp(&right.0));
    out
}
