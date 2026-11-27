//! `POST /logout` 与各客户端清理逻辑的沙箱测试。
//!
//! 直接调用 `logout::run_with` 时把路径全部指到临时目录、运行态用 `Running` 固定，
//! 不碰真实客户端；HTTP 层用假执行器验证鉴权与状态码映射。

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::logout::{run_with, Deps, LogoutRequest, LogoutRunner, Running};
use ofa_sidecar::probe::{ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::security::SecurityConfig;
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

use wb_switch_core::modules::vscode_cn_inject::{
    self, CODEBUDDY_CN_TARGET, CODEBUDDY_INTL_TARGET,
};

const TOKEN: &str = "logout-test-token";
const JETBRAINS_SECRET_KEY: &str = "Tencent-Cloud.coding-copilot.new.accessToken";

// ---------------------------------------------------------------------------
// 沙箱与夹具
// ---------------------------------------------------------------------------

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(tag: &str) -> Self {
        let path = std::env::temp_dir().join(format!(
            "ofa-sidecar-logout-{tag}-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir_all(&path).unwrap();
        Self { path }
    }

    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

fn deps() -> Deps {
    Deps {
        running: Running::default(),
        workbuddy_auth: None,
        ide_db: None,
        vscode_db: None,
        cli_settings: None,
        jetbrains_root: None,
    }
}

fn logout(target: &str, variant: Option<&str>, deps: &Deps) -> Result<Value, RunError> {
    run_with(
        LogoutRequest {
            target: target.to_string(),
            variant: variant.map(str::to_string),
        },
        deps,
    )
}

/// 建一张真实的 `ItemTable`（state.vscdb 的最小形态）。
fn create_item_table(path: &Path, rows: &[(&str, &str)]) {
    let conn = rusqlite::Connection::open(path).unwrap();
    conn.execute(
        "CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)",
        [],
    )
    .unwrap();
    for (key, value) in rows {
        conn.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?1, ?2)",
            rusqlite::params![key, value],
        )
        .unwrap();
    }
}

fn has_item(path: &Path, key: &str) -> bool {
    let conn = rusqlite::Connection::open(path).unwrap();
    conn.query_row(
        "SELECT COUNT(*) FROM ItemTable WHERE key = ?1",
        [key],
        |row| row.get::<_, i64>(0),
    )
    .unwrap()
        > 0
}

fn count_items(path: &Path) -> i64 {
    let conn = rusqlite::Connection::open(path).unwrap();
    conn.query_row("SELECT COUNT(*) FROM ItemTable", [], |row| row.get(0))
        .unwrap()
}

/// 造一个「装了插件」的 JetBrains 配置目录。
fn make_jetbrains_target(root: &Path, name: &str, entries: &[(String, String)]) {
    let config = root.join(name);
    std::fs::create_dir_all(config.join("plugins").join("coding-copilot-1.2.3")).unwrap();
    std::fs::create_dir_all(config.join("options")).unwrap();
    std::fs::write(
        config.join("options/secret-storage.xml"),
        ofa_sidecar::switch::jetbrains::serialize_secret_entries(entries),
    )
    .unwrap();
}

// ---------------------------------------------------------------------------
// WorkBuddy
// ---------------------------------------------------------------------------

#[test]
fn workbuddy_logout_removes_only_the_requested_variant() {
    let dir = TempDir::new("wb-cn");
    let cn = dir.path().join("workbuddy-desktop.info");
    let ai = dir.path().join("workbuddy-desktop-ai.info");
    std::fs::write(
        &cn,
        json!({"account": {"uid": "uid-plain-cn"}, "auth": {"accessToken": "token-cn-value"}})
            .to_string(),
    )
    .unwrap();
    std::fs::write(&ai, "{}").unwrap();

    let mut deps = deps();
    deps.workbuddy_auth = Some(cn.clone());
    let value = logout("workbuddy", Some("cn"), &deps).expect("应成功");

    assert_eq!(value["ok"], true);
    assert_eq!(value["target"], "workbuddy");
    assert_eq!(value["variant"], "cn");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("已退出"));
    assert!(!cn.exists(), "目标档位登录文件应被删除");
    assert!(ai.exists(), "另一档不得被动");

    let text = value.to_string();
    assert!(!text.contains("token-cn-value"));
    assert!(!text.contains("uid-plain-cn"));
}

#[test]
fn workbuddy_logout_is_idempotent_when_not_logged_in() {
    let dir = TempDir::new("wb-idempotent");
    let mut deps = deps();
    deps.workbuddy_auth = Some(dir.path().join("missing.info"));
    let value = logout("workbuddy", Some("ai"), &deps).expect("缺文件也应成功");
    assert_eq!(value["cleared"], true);
    assert_eq!(value["variant"], "ai");
    assert!(
        value["message"].as_str().unwrap().contains("本就未登录"),
        "{value}"
    );
}

#[test]
fn workbuddy_logout_refuses_while_running() {
    let dir = TempDir::new("wb-running");
    let cn = dir.path().join("workbuddy-desktop.info");
    std::fs::write(&cn, "{}").unwrap();
    let mut deps = deps();
    deps.workbuddy_auth = Some(cn.clone());
    deps.running.workbuddy_cn = true;

    let error = logout("workbuddy", Some("cn"), &deps).expect_err("运行中应拒绝");
    assert_eq!(error.code, "client_running");
    assert!(error.message.contains("请先退出应用"), "{}", error.message);
    assert!(cn.exists(), "被拒绝时不得动文件");
}

// ---------------------------------------------------------------------------
// CodeBuddy IDE / VS Code：SQLite secret 行
// ---------------------------------------------------------------------------

#[test]
fn ide_logout_deletes_only_the_secret_row() {
    let dir = TempDir::new("ide-delete");
    let db = dir.path().join("state.vscdb");
    let cn_key = vscode_cn_inject::secret_storage_item_key_for(&CODEBUDDY_CN_TARGET);
    let intl_key = vscode_cn_inject::secret_storage_item_key_for(&CODEBUDDY_INTL_TARGET);
    create_item_table(
        &db,
        &[
            (&cn_key, "v10-cn-encrypted"),
            (&intl_key, "v10-intl-encrypted"),
            ("unrelated.key", "keep-me"),
        ],
    );

    let mut deps = deps();
    deps.ide_db = Some(db.clone());
    let value = logout("ide", Some("cn"), &deps).expect("应成功");

    assert_eq!(value["variant"], "cn");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("已退出"));
    assert!(!has_item(&db, &cn_key), "本档 secret 行应被删除");
    assert!(has_item(&db, &intl_key), "另一档 secret 不得删");
    assert!(has_item(&db, "unrelated.key"), "其它行不得动");
    assert_eq!(count_items(&db), 2);
}

#[test]
fn ide_logout_is_idempotent_without_db_or_table() {
    let dir = TempDir::new("ide-idempotent");
    let mut deps = deps();
    deps.ide_db = Some(dir.path().join("missing.vscdb"));
    let value = logout("ide", Some("ai"), &deps).expect("DB 不存在也应成功");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));

    // 空库（没有 ItemTable）：同样视为未登录。
    let empty = dir.path().join("empty.vscdb");
    rusqlite::Connection::open(&empty).unwrap();
    deps.ide_db = Some(empty);
    let value = logout("ide", Some("cn"), &deps).expect("空库不应报错");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));
}

#[test]
fn ide_logout_refuses_while_running() {
    let dir = TempDir::new("ide-running");
    let db = dir.path().join("state.vscdb");
    let key = vscode_cn_inject::secret_storage_item_key_for(&CODEBUDDY_INTL_TARGET);
    create_item_table(&db, &[(&key, "v10-x")]);

    let mut deps = deps();
    deps.ide_db = Some(db.clone());
    deps.running.ide_intl = true;
    let error = logout("ide", Some("ai"), &deps).expect_err("运行中应拒绝");
    assert_eq!(error.code, "client_running");
    assert!(error.message.contains("请先退出应用"));
    assert!(has_item(&db, &key), "被拒绝时不得删行");
}

#[test]
fn vscode_logout_deletes_only_the_secret_row() {
    let dir = TempDir::new("vscode-delete");
    let db = dir.path().join("state.vscdb");
    let key = vscode_cn_inject::secret_storage_item_key_for(
        &ofa_sidecar::switch::vscode::VSCODE_TARGET,
    );
    create_item_table(&db, &[(&key, "v10-token"), ("chatInputDraft", "draft")]);

    let mut deps = deps();
    deps.vscode_db = Some(db.clone());
    let value = logout("vscode", None, &deps).expect("应成功");
    assert_eq!(value["variant"], Value::Null);
    assert_eq!(value["cleared"], true);
    assert!(!has_item(&db, &key));
    assert!(has_item(&db, "chatInputDraft"));
}

#[test]
fn vscode_logout_refuses_while_running() {
    let dir = TempDir::new("vscode-running");
    let db = dir.path().join("state.vscdb");
    let key = vscode_cn_inject::secret_storage_item_key_for(
        &ofa_sidecar::switch::vscode::VSCODE_TARGET,
    );
    create_item_table(&db, &[(&key, "v10-token")]);
    let mut deps = deps();
    deps.vscode_db = Some(db.clone());
    deps.running.vscode = true;

    let error = logout("vscode", None, &deps).expect_err("运行中应拒绝");
    assert_eq!(error.code, "client_running");
    assert!(error.message.contains("请先退出应用"));
    assert!(has_item(&db, &key));
}

// ---------------------------------------------------------------------------
// CodeBuddy CLI：settings.json env
// ---------------------------------------------------------------------------

#[test]
fn cli_logout_removes_only_the_auth_token() {
    let dir = TempDir::new("cli-delete");
    let settings = dir.path().join("settings.json");
    std::fs::write(
        &settings,
        serde_json::to_string_pretty(&json!({
            "env": {
                "CODEBUDDY_AUTH_TOKEN": "cli-secret-token-value",
                "CODEBUDDY_INTERNET_ENVIRONMENT": "internal"
            },
            "theme": "dark"
        }))
        .unwrap(),
    )
    .unwrap();

    let mut deps = deps();
    deps.cli_settings = Some(settings.clone());
    let value = logout("cli", None, &deps).expect("应成功");

    assert_eq!(value["variant"], Value::Null);
    assert_eq!(value["cleared"], true);
    let written: Value = serde_json::from_str(&std::fs::read_to_string(&settings).unwrap()).unwrap();
    assert!(written["env"].get("CODEBUDDY_AUTH_TOKEN").is_none());
    assert_eq!(written["env"]["CODEBUDDY_INTERNET_ENVIRONMENT"], "internal");
    assert_eq!(written["theme"], "dark");
    assert!(!value.to_string().contains("cli-secret-token-value"));
}

#[test]
fn cli_logout_is_idempotent_without_token_or_file() {
    let dir = TempDir::new("cli-idempotent");
    let mut deps = deps();

    deps.cli_settings = Some(dir.path().join("missing.json"));
    let value = logout("cli", None, &deps).expect("缺文件也应成功");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));

    // 有 settings 但没有 token：不改写文件（逐字节不变）。
    let settings = dir.path().join("settings.json");
    let original = "{\n  \"env\": {\n    \"CODEBUDDY_INTERNET_ENVIRONMENT\": \"internal\"\n  }\n}";
    std::fs::write(&settings, original).unwrap();
    deps.cli_settings = Some(settings.clone());
    let value = logout("cli", None, &deps).expect("无 token 也应成功");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));
    assert_eq!(std::fs::read_to_string(&settings).unwrap(), original);
}

#[test]
fn cli_logout_rejects_broken_json_without_touching_it() {
    let dir = TempDir::new("cli-broken");
    let settings = dir.path().join("settings.json");
    std::fs::write(&settings, "not json at all").unwrap();

    let mut deps = deps();
    deps.cli_settings = Some(settings.clone());
    let error = logout("cli", None, &deps).expect_err("坏 JSON 应报错");
    assert_eq!(error.code, "logout_failed");
    assert_eq!(std::fs::read_to_string(&settings).unwrap(), "not json at all");
}

// ---------------------------------------------------------------------------
// JetBrains：secret-storage.xml
// ---------------------------------------------------------------------------

#[test]
fn jetbrains_logout_clears_every_installed_ide() {
    let dir = TempDir::new("jb-delete");
    let root = dir.path().join("JetBrains");
    std::fs::create_dir_all(&root).unwrap();
    for name in ["IntelliJIdea2025.3", "PyCharmCE2024.1"] {
        make_jetbrains_target(
            &root,
            name,
            &[
                (JETBRAINS_SECRET_KEY.to_string(), format!("encrypted-{name}")),
                ("other.plugin.key".to_string(), "keep-me".to_string()),
            ],
        );
    }

    let mut deps = deps();
    deps.jetbrains_root = Some(root.clone());
    let value = logout("jetbrains", None, &deps).expect("应成功");
    assert_eq!(value["variant"], Value::Null);
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("已退出"));

    for name in ["IntelliJIdea2025.3", "PyCharmCE2024.1"] {
        let path = root.join(name).join("options/secret-storage.xml");
        let entries =
            ofa_sidecar::switch::jetbrains::parse_secret_entries(&std::fs::read_to_string(&path).unwrap());
        assert!(
            !entries.iter().any(|(key, _)| key == JETBRAINS_SECRET_KEY),
            "{name} 的会话 key 应被删除"
        );
        assert_eq!(
            entries
                .iter()
                .find(|(key, _)| key == "other.plugin.key")
                .map(|(_, value)| value.as_str()),
            Some("keep-me"),
            "{name} 的其它 Entry 必须保留"
        );
    }
    assert!(!value.to_string().contains("encrypted-"));
}

#[test]
fn jetbrains_logout_is_idempotent_without_plugin_file_or_key() {
    let dir = TempDir::new("jb-idempotent");
    let mut deps = deps();

    // 配置根都不存在。
    deps.jetbrains_root = Some(dir.path().join("nope"));
    let value = logout("jetbrains", None, &deps).expect("无配置根也应成功");
    assert_eq!(value["cleared"], true);
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));

    // 有插件目录但没有 secret-storage.xml。
    let root = dir.path().join("JetBrains");
    std::fs::create_dir_all(root.join("IntelliJIdea2025.3/plugins/coding-copilot-1.0")).unwrap();
    deps.jetbrains_root = Some(root.clone());
    let value = logout("jetbrains", None, &deps).expect("无文件也应成功");
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));

    // 有文件但没有会话 key：不改写。
    make_jetbrains_target(
        &root,
        "PyCharmCE2024.1",
        &[("other.key".to_string(), "other-value".to_string())],
    );
    let path = root.join("PyCharmCE2024.1/options/secret-storage.xml");
    let before = std::fs::read_to_string(&path).unwrap();
    let value = logout("jetbrains", None, &deps).expect("无 key 也应成功");
    assert!(value["message"].as_str().unwrap().contains("本就未登录"));
    assert_eq!(std::fs::read_to_string(&path).unwrap(), before);
}

#[test]
fn jetbrains_logout_refuses_while_running() {
    let dir = TempDir::new("jb-running");
    let root = dir.path().join("JetBrains");
    std::fs::create_dir_all(&root).unwrap();
    make_jetbrains_target(
        &root,
        "IntelliJIdea2025.3",
        &[(JETBRAINS_SECRET_KEY.to_string(), "encrypted".to_string())],
    );
    let path = root.join("IntelliJIdea2025.3/options/secret-storage.xml");
    let before = std::fs::read_to_string(&path).unwrap();

    let mut deps = deps();
    deps.jetbrains_root = Some(root);
    deps.running.jetbrains = true;
    let error = logout("jetbrains", None, &deps).expect_err("运行中应拒绝");
    assert_eq!(error.code, "client_running");
    assert!(error.message.contains("请先退出应用"));
    assert_eq!(std::fs::read_to_string(&path).unwrap(), before);
}

// ---------------------------------------------------------------------------
// 参数校验
// ---------------------------------------------------------------------------

#[test]
fn missing_variant_and_unknown_target_are_rejected_before_any_write() {
    let deps = deps();
    for target in ["workbuddy", "ide"] {
        let error = logout(target, None, &deps).expect_err("缺 variant");
        assert_eq!(error.code, "invalid_request");
        assert!(error.message.contains("variant"));
    }
    for (target, variant) in [("nope", Some("cn")), ("all", Some("cn"))] {
        let error = logout(target, variant, &deps).expect_err("未知 target");
        assert_eq!(error.code, "invalid_request");
    }
    let error = logout("workbuddy", Some("intl"), &deps).expect_err("非法 variant");
    assert_eq!(error.code, "invalid_request");
}

// ---------------------------------------------------------------------------
// HTTP 层
// ---------------------------------------------------------------------------

struct NoopProbe;
impl ClientsProbe for NoopProbe {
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
            probed_at: "2026-01-01T00:00:00+08:00".to_string(),
        }
    }
}

struct NoopRunner;
impl SwitchRunner for NoopRunner {
    fn name(&self) -> &'static str {
        "noop"
    }
    fn run(&self, _input: &SwitchInput, _progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        Err(RunError::not_supported("测试不执行切号"))
    }
}

#[derive(Clone, Copy)]
enum Fixed {
    Ok,
    Busy,
    Fail,
}

struct FixedLogout {
    outcome: Fixed,
    calls: Arc<AtomicUsize>,
}

impl LogoutRunner for FixedLogout {
    fn name(&self) -> &'static str {
        "fixed"
    }
    fn run(&self, _request: LogoutRequest) -> Result<Value, RunError> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        match self.outcome {
            Fixed::Ok => Ok(json!({
                "ok": true,
                "target": "workbuddy",
                "variant": "cn",
                "cleared": true,
                "message": "已退出 WorkBuddy 登录",
            })),
            Fixed::Busy => Err(RunError::client_running(
                "WorkBuddy 正在运行，请先退出应用后再退出登录",
            )),
            Fixed::Fail => Err(RunError::logout_failed("清理客户端登录态失败")),
        }
    }
}

fn app_with(
    security: SecurityConfig,
    logout: Option<Arc<dyn LogoutRunner>>,
) -> Router {
    let state = AppState::with_parts(Arc::new(NoopProbe), Arc::new(NoopRunner))
        .with_security(Arc::new(security));
    let state = match logout {
        Some(runner) => state.with_logout_runner(runner),
        None => state,
    };
    router(state)
}

async fn post(app: &Router, body: Value, token: Option<&str>) -> (StatusCode, Value) {
    let mut builder = Request::builder()
        .method("POST")
        .uri("/logout")
        .header("content-type", "application/json");
    if let Some(token) = token {
        builder = builder.header("X-OFA-Sidecar-Token", token);
    }
    let response = app
        .clone()
        .oneshot(builder.body(Body::from(body.to_string())).unwrap())
        .await
        .unwrap();
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 1 << 20).await.unwrap();
    (status, serde_json::from_slice(&bytes).unwrap_or(Value::Null))
}

#[tokio::test]
async fn http_logout_requires_the_sidecar_token() {
    let calls = Arc::new(AtomicUsize::new(0));
    let app = app_with(
        SecurityConfig::permissive().with_token(TOKEN),
        Some(Arc::new(FixedLogout {
            outcome: Fixed::Ok,
            calls: calls.clone(),
        })),
    );

    let (status, body) = post(&app, json!({"target": "workbuddy", "variant": "cn"}), None).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    assert_eq!(body["error"]["code"], "unauthorized");
    assert_eq!(calls.load(Ordering::SeqCst), 0, "鉴权失败不应执行");

    let (status, body) = post(
        &app,
        json!({"target": "workbuddy", "variant": "cn"}),
        Some(TOKEN),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], true);
    assert_eq!(body["target"], "workbuddy");
    assert_eq!(body["variant"], "cn");
    assert_eq!(body["cleared"], true);
    assert_eq!(body["message"], "已退出 WorkBuddy 登录");
}

#[tokio::test]
async fn http_logout_maps_client_running_to_409() {
    let app = app_with(
        SecurityConfig::permissive(),
        Some(Arc::new(FixedLogout {
            outcome: Fixed::Busy,
            calls: Arc::new(AtomicUsize::new(0)),
        })),
    );
    let (status, body) = post(&app, json!({"target": "workbuddy", "variant": "cn"}), None).await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(body["error"]["code"], "client_running");
    assert!(body["error"]["message"]
        .as_str()
        .unwrap()
        .contains("请先退出应用"));
}

#[tokio::test]
async fn http_logout_maps_failures_to_500() {
    let app = app_with(
        SecurityConfig::permissive(),
        Some(Arc::new(FixedLogout {
            outcome: Fixed::Fail,
            calls: Arc::new(AtomicUsize::new(0)),
        })),
    );
    let (status, body) = post(&app, json!({"target": "vscode"}), None).await;
    assert_eq!(status, StatusCode::INTERNAL_SERVER_ERROR);
    assert_eq!(body["error"]["code"], "logout_failed");
}

#[tokio::test]
async fn http_logout_rejects_bad_requests_through_the_real_runner() {
    // 用真实执行器但只发「参数非法」的请求：校验在碰任何文件之前返回。
    let app = app_with(SecurityConfig::permissive(), None);

    for body in [
        json!({"target": "nope"}),
        json!({"target": "all", "variant": "cn"}),
        json!({"target": "workbuddy"}),
        json!({"target": "ide"}),
        json!({"target": "workbuddy", "variant": "intl"}),
    ] {
        let (status, payload) = post(&app, body.clone(), None).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
        assert_eq!(payload["error"]["code"], "invalid_request", "{body}");
    }
}

#[tokio::test]
async fn http_logout_rejects_malformed_json() {
    let app = app_with(SecurityConfig::permissive(), None);
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method("POST")
                .uri("/logout")
                .header("content-type", "application/json")
                .body(Body::from("{not json"))
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    let bytes = to_bytes(response.into_body(), 1 << 20).await.unwrap();
    let body: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(body["error"]["code"], "invalid_request");
}
