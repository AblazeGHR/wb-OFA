//! 安全加固验收测试：可选鉴权、会话 id 校验、roots 策略、路径逃逸与错误体脱敏。
//!
//! 全部在临时沙箱里跑：不碰真实客户端，不改 `~/.wb-switch`。

use std::path::Path;
use std::sync::Arc;

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::probe::{ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::security::SecurityConfig;
use ofa_sidecar::sessions::CopyRunner;
use ofa_sidecar::sessions::CopyRequest;
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

mod support;

use support::TempDir;

// ---------------------------------------------------------------------------
// 夹具
// ---------------------------------------------------------------------------

fn build_workbuddy(root: &Path) {
    std::fs::create_dir_all(root).unwrap();
    let conn = rusqlite::Connection::open(root.join("workbuddy.db")).unwrap();
    conn.execute_batch(
        "CREATE TABLE sessions (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, cwd TEXT, title TEXT,
            custom_title TEXT, created_at INTEGER, updated_at INTEGER,
            deleted_at INTEGER, is_playground INTEGER DEFAULT 0
        );",
    )
    .unwrap();
    conn.execute(
        "INSERT INTO sessions VALUES ('sess-one','uid-src','D:\\work\\alpha','会话','会话',
          1700000000000,1700000001000,NULL,0)",
        [],
    )
    .unwrap();
    drop(conn);
    let dir = root.join("projects").join("alpha");
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(
        dir.join("sess-one.jsonl"),
        json!({"type":"user","sessionId":"sess-one","text":"你好"}).to_string() + "\n",
    )
    .unwrap();
}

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

/// 复制执行器：本文件的用例都在 400/401 阶段被挡下，正常路径不依赖它。
struct NeverCopy;
impl CopyRunner for NeverCopy {
    fn name(&self) -> &'static str {
        "never"
    }
    fn run(&self, _request: &CopyRequest, _progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        Ok(json!({"ok": true, "copiedCount": 0, "copies": []}))
    }
}

fn app(security: SecurityConfig) -> Router {
    router(
        AppState::with_runners(Arc::new(FakeProbe), Arc::new(IdleSwitch), Arc::new(NeverCopy))
            .with_security(Arc::new(security)),
    )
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

fn get(uri: &str) -> Request<Body> {
    Request::builder().uri(uri).body(Body::empty()).unwrap()
}

fn post_json(uri: &str, body: Value, token: Option<&str>) -> Request<Body> {
    let mut builder = Request::builder()
        .method("POST")
        .uri(uri)
        .header("content-type", "application/json");
    if let Some(token) = token {
        builder = builder.header("x-ofa-sidecar-token", token);
    }
    builder.body(Body::from(body.to_string())).unwrap()
}

fn list_uri(root: &Path) -> String {
    format!(
        "/sessions?client=workbuddy&accountId=acc&uid=uid-src&variant=cn&roots={}",
        root.to_string_lossy().replace('\\', "/")
    )
}

fn copy_body(root: &Path, session_id: &str) -> Value {
    json!({
        "client": "workbuddy",
        "fromAccountId": "acc_a",
        "toAccountId": "acc_b",
        "sessionIds": [session_id],
        "options": {"restart": false},
        "fromAccount": {"uid": "uid-src", "variant": "cn"},
        "toAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [root.to_string_lossy().replace('\\', "/")]
    })
}

// ---------------------------------------------------------------------------
// 1) 可选鉴权
// ---------------------------------------------------------------------------

#[tokio::test]
async fn auth_missing_token_is_rejected_on_every_endpoint() {
    let root = TempDir::new("sec-auth-missing");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive().with_token("top-secret-token"));

    for uri in [list_uri(root.path()), "/clients".to_string(), "/jobs/job_x".to_string()] {
        let (status, value) = send(&app, get(&uri)).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED, "{uri} 应要求鉴权");
        assert_eq!(value["error"]["code"], "unauthorized");
    }

    let (status, value) = send(
        &app,
        post_json(
            "/sessions/copy",
            copy_body(root.path(), "sess-one"),
            None,
        ),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    assert_eq!(value["error"]["code"], "unauthorized");
}

#[tokio::test]
async fn auth_wrong_token_is_rejected_including_same_length_values() {
    let root = TempDir::new("sec-auth-wrong");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive().with_token("top-secret-token"));

    // 等长但不同：恒时比较必须仍然判否。
    let (status, value) = send(
        &app,
        Request::builder()
            .uri(list_uri(root.path()))
            .header("x-ofa-sidecar-token", "top-secret-tokeN")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    assert_eq!(value["error"]["code"], "unauthorized");

    // 长度不同：同样 401（而不是 panic 或 500）。
    let (status, _) = send(
        &app,
        Request::builder()
            .uri(list_uri(root.path()))
            .header("x-ofa-sidecar-token", "short")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);

    // 空 token。
    let (status, _) = send(
        &app,
        Request::builder()
            .uri(list_uri(root.path()))
            .header("x-ofa-sidecar-token", "")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn auth_correct_token_is_accepted_and_health_is_exempt() {
    let root = TempDir::new("sec-auth-ok");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive().with_token("top-secret-token"));

    let (status, value) = send(
        &app,
        Request::builder()
            .uri(list_uri(root.path()))
            .header("x-ofa-sidecar-token", "top-secret-token")
            .body(Body::empty())
            .unwrap(),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["sessions"].as_array().unwrap().len(), 1);

    // /health 不要求 token（主服务探活用）。
    let (status, value) = send(&app, get("/health")).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(value["ok"], true);
}

#[tokio::test]
async fn auth_unset_keeps_local_development_flow() {
    let root = TempDir::new("sec-auth-off");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive());
    let (status, value) = send(&app, get(&list_uri(root.path()))).await;
    assert_eq!(status, StatusCode::OK, "{value}");
}

// ---------------------------------------------------------------------------
// 2) 会话 id 校验
// ---------------------------------------------------------------------------

#[tokio::test]
async fn session_detail_rejects_traversal_absolute_and_control_ids() {
    let root = TempDir::new("sec-id-detail");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive());
    let roots = root.path().to_string_lossy().replace('\\', "/");

    // 逐类非法 id：路径穿越、盘符绝对路径、NUL、超长。
    let long_id = "a".repeat(129);
    for bad in [
        "..%2Fevil",          // ../evil
        "..%5Cevil",          // ..\evil
        "C%3A%5CWindows",     // C:\Windows
        "%2Fetc%2Fpasswd",    // /etc/passwd
        "abc%00def",          // NUL 字节
        &long_id,
    ] {
        let uri = format!(
            "/sessions/workbuddy/{bad}?accountId=acc&uid=uid-src&variant=cn&roots={roots}"
        );
        let (status, value) = send(&app, get(&uri)).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{bad} 应被拒绝: {value}");
        assert_eq!(value["error"]["code"], "invalid_request", "{bad}");
    }
}

#[tokio::test]
async fn session_detail_accepts_a_well_formed_id() {
    let root = TempDir::new("sec-id-ok");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive());
    let uri = format!(
        "/sessions/workbuddy/sess-one?accountId=acc&uid=uid-src&variant=cn&roots={}",
        root.path().to_string_lossy().replace('\\', "/")
    );
    let (status, value) = send(&app, get(&uri)).await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["id"], "sess-one");

    // 合法但不存在 → 404（证明是「没找到」而不是「非法」）。
    let uri = format!(
        "/sessions/workbuddy/sess-missing?accountId=acc&uid=uid-src&variant=cn&roots={}",
        root.path().to_string_lossy().replace('\\', "/")
    );
    let (status, value) = send(&app, get(&uri)).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(value["error"]["code"], "session_not_found");
}

#[tokio::test]
async fn copy_rejects_illegal_session_ids_before_queueing() {
    let root = TempDir::new("sec-id-copy");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive());
    for bad in [
        "../evil",
        "..\\evil",
        "C:\\Windows\\system32",
        "/etc/passwd",
        "abc\0def",
        "a/b",
    ] {
        let (status, value) = send(
            &app,
            post_json("/sessions/copy", copy_body(root.path(), bad), None),
        )
        .await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{bad:?} 应被拒绝: {value}");
        assert_eq!(value["error"]["code"], "invalid_request");
    }
    // 超长 id 单独一条（避免 JSON 里塞 129 个字符影响可读性）。
    let (status, _) = send(
        &app,
        post_json("/sessions/copy", copy_body(root.path(), &"a".repeat(129)), None),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn sync_rejects_illegal_link_ids() {
    let root = TempDir::new("sec-id-sync");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive());
    let roots = root.path().to_string_lossy().replace('\\', "/");

    let body = json!({
        "client": "workbuddy",
        "link": {
            "sourceAccountId": "acc_a",
            "sourceSessionId": "../escape",
            "copies": [{"accountId": "acc_b", "sessionId": "sess-dst"}]
        },
        "targetAccountId": "acc_b",
        "options": {"overwrite": false},
        "sourceAccount": {"uid": "uid-src", "variant": "cn"},
        "targetAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [roots]
    });
    let (status, value) = send(&app, post_json("/sessions/sync", body, None)).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{value}");
    assert_eq!(value["error"]["code"], "invalid_request");

    // 目标副本 id 非法同样拒绝。
    let body = json!({
        "client": "workbuddy",
        "link": {
            "sourceAccountId": "acc_a",
            "sourceSessionId": "sess-one",
            "copies": [{"accountId": "acc_b", "sessionId": "..\\escape"}]
        },
        "targetAccountId": "acc_b",
        "options": {"overwrite": false},
        "sourceAccount": {"uid": "uid-src", "variant": "cn"},
        "targetAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [roots]
    });
    let (status, value) = send(&app, post_json("/sessions/sync", body, None)).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{value}");
    assert_eq!(value["error"]["code"], "invalid_request");
}

// ---------------------------------------------------------------------------
// 3) roots 策略
// ---------------------------------------------------------------------------

#[tokio::test]
async fn roots_outside_home_are_rejected_without_leaking_the_path() {
    let root = TempDir::new("sec-roots-outside");
    build_workbuddy(root.path());
    // home 指到别处 → 沙箱就是"越界路径"。
    let config = SecurityConfig::permissive().with_home("C:\\Windows");
    let app = app(config);
    let (status, value) = send(&app, get(&list_uri(root.path()))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{value}");
    assert_eq!(value["error"]["code"], "invalid_request");

    let message = value["error"]["message"].as_str().unwrap();
    assert!(!message.contains("Temp"), "错误体不得回显路径：{message}");
    assert!(!message.contains(&root.path().to_string_lossy().to_string()));
    let details = value["error"]["details"].to_string();
    assert!(!details.contains("Temp"), "details 也不得回显路径：{details}");
}

#[tokio::test]
async fn roots_inside_home_are_allowed() {
    let root = TempDir::new("sec-roots-inside");
    build_workbuddy(root.path());
    let app = app(SecurityConfig::permissive());
    let (status, value) = send(&app, get(&list_uri(root.path()))).await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(value["sessions"].as_array().unwrap().len(), 1);
}

#[tokio::test]
async fn roots_allowlist_permits_an_explicit_exception() {
    let root = TempDir::new("sec-roots-allow");
    build_workbuddy(root.path());
    let config = SecurityConfig::permissive()
        .with_home("C:\\Windows")
        .with_allowed_roots(vec![root.path().to_path_buf()]);
    let app = app(config);
    let (status, value) = send(&app, get(&list_uri(root.path()))).await;
    assert_eq!(status, StatusCode::OK, "{value}");
}

#[tokio::test]
async fn symlinked_root_that_escapes_home_is_rejected() {
    let outside = TempDir::new("sec-symlink-outside");
    build_workbuddy(outside.path());
    let link_parent = TempDir::new("sec-symlink-parent");
    let link = link_parent.path().join("root-link");

    // Windows 建符号链接需要开发者模式/管理员；建不出来就跳过（其余用例已覆盖前缀判定）。
    if !try_symlink_dir(outside.path(), &link) {
        eprintln!("skip: 当前环境无法创建目录符号链接");
        return;
    }

    let config = SecurityConfig::permissive().with_home(link_parent.path());
    let app = app(config);
    let (status, value) = send(&app, get(&list_uri(&link))).await;
    // 链接解析后落在 home 之外 → 400；错误体不出现真实目标路径。
    assert_eq!(status, StatusCode::BAD_REQUEST, "{value}");
    let message = value["error"]["message"].as_str().unwrap();
    assert!(!message.contains("symlink-outside"), "{message}");
}

#[cfg(windows)]
fn try_symlink_dir(target: &Path, link: &Path) -> bool {
    std::os::windows::fs::symlink_dir(target, link).is_ok()
}

#[cfg(not(windows))]
fn try_symlink_dir(target: &Path, link: &Path) -> bool {
    std::os::unix::fs::symlink(target, link).is_ok()
}

// ---------------------------------------------------------------------------
// 4) 错误体脱敏（对既有路径类错误同样生效）
// ---------------------------------------------------------------------------

#[tokio::test]
async fn error_bodies_mask_client_paths() {
    let root = TempDir::new("sec-mask");
    // 不建库：枚举会走「没有数据库 → 空列表」，这里改用不存在的数据根触发 client_not_installed。
    let missing = root.path().join("no-such-client-dir");
    let app = app(SecurityConfig::permissive());
    let body = json!({
        "client": "vscode",
        "fromAccountId": "acc_a",
        "toAccountId": "acc_b",
        "sessionIds": ["sess-one"],
        "options": {"restart": false},
        "fromAccount": {"uid": "uid-src", "variant": "cn"},
        "toAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [missing.to_string_lossy().replace('\\', "/")]
    });
    let (status, value) = send(&app, post_json("/sessions/copy", body, None)).await;
    // 任务已排队，失败在 job 里（job.result 不是错误体）；这里断言 HTTP 层没把路径回显。
    assert_eq!(status, StatusCode::ACCEPTED, "{value}");
    assert!(!value.to_string().contains("no-such-client-dir"));

    // 同步是同步接口：直接看错误体是否被脱敏。
    let sync_body = json!({
        "client": "vscode",
        "link": {
            "sourceAccountId": "acc_a",
            "sourceSessionId": "sess-one",
            "copies": [{"accountId": "acc_b", "sessionId": "sess-two"}]
        },
        "targetAccountId": "acc_b",
        "options": {"overwrite": false},
        "sourceAccount": {"uid": "uid-src", "variant": "cn"},
        "targetAccount": {"uid": "uid-dst", "variant": "cn"},
        "roots": [missing.to_string_lossy().replace('\\', "/")]
    });
    let (status, value) = send(&app, post_json("/sessions/sync", sync_body, None)).await;
    // 数据根不存在时由适配器报 client_state_error / session_not_found；无论哪种都不得回显全路径。
    assert!(status.is_client_error(), "{value}");
    let text = value.to_string();
    assert!(!text.contains("no-such-client-dir"), "错误体泄漏了路径：{text}");
    assert!(!text.contains(&root.path().to_string_lossy().to_string()));
}


