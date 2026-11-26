//! HTTP 契约测试：health / clients / 请求解析 / 并发冲突 / 结构化失败。
//!
//! 全程注入假探测器与假执行器：不碰真实客户端、不写任何客户端文件、不起子进程。

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex};

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::probe::{ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

// ---------------------------------------------------------------------------
// 测试替身
// ---------------------------------------------------------------------------

struct FakeProbe;

fn client(target: &'static str, installed: bool, running: bool, supported: bool) -> ClientInfo {
    ClientInfo {
        target,
        installed,
        running,
        running_known: true,
        account_id: None,
        accounts: Vec::new(),
        version: None,
        supported,
        detail: json!({ "fake": true }),
    }
}

impl ClientsProbe for FakeProbe {
    fn probe(&self, _include_accounts: bool) -> ClientsReport {
        ClientsReport {
            clients: vec![
                client("workbuddy", true, true, true),
                client("ide", true, false, false),
                client("cli", false, false, cfg!(windows)),
                client("vscode", true, false, false),
                client("jetbrains", false, false, false),
            ],
            probed_at: "2026-01-02T03:04:05+08:00".to_string(),
        }
    }
}

/// 可控制的闸门：让第一个任务停在执行中，以便稳定复现并发冲突。
#[derive(Clone, Default)]
struct Gate(Arc<(Mutex<bool>, Condvar)>);

impl Gate {
    fn wait(&self) {
        let (lock, condvar) = &*self.0;
        let mut open = lock.lock().expect("gate mutex");
        while !*open {
            open = condvar.wait(open).expect("gate wait");
        }
    }

    fn open(&self) {
        let (lock, condvar) = &*self.0;
        let mut open = lock.lock().expect("gate mutex");
        *open = true;
        condvar.notify_all();
    }
}

struct TestRunner {
    gate: Gate,
    outcome: Mutex<Result<Value, RunError>>,
    calls: AtomicUsize,
}

impl TestRunner {
    fn new(gate: Gate, outcome: Result<Value, RunError>) -> Self {
        Self {
            gate,
            outcome: Mutex::new(outcome),
            calls: AtomicUsize::new(0),
        }
    }
}

impl SwitchRunner for TestRunner {
    fn name(&self) -> &'static str {
        "test"
    }

    fn run(&self, input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        progress(50, &format!("正在处理 {} 个账号", 1));
        self.gate.wait();
        let _ = input;
        self.outcome
            .lock()
            .expect("outcome mutex")
            .clone()
    }
}

// ---------------------------------------------------------------------------
// 辅助
// ---------------------------------------------------------------------------

fn app(probe: Arc<dyn ClientsProbe>, runner: Arc<dyn SwitchRunner>) -> Router {
    router(AppState::with_parts(probe, runner))
}

async fn send(app: &Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.clone().oneshot(request).await.expect("请求应被处理");
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 256 * 1024)
        .await
        .expect("读取响应体");
    let value = if bytes.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&bytes).expect("响应体应是 JSON")
    };
    (status, value)
}

fn get(uri: &str) -> Request<Body> {
    Request::builder()
        .method("GET")
        .uri(uri)
        .body(Body::empty())
        .expect("构造 GET 请求")
}

fn post_switch(body: Value) -> Request<Body> {
    Request::builder()
        .method("POST")
        .uri("/switch")
        .header("content-type", "application/json")
        .body(Body::from(body.to_string()))
        .expect("构造 POST 请求")
}

fn switch_body(target: &str, token: &str) -> Value {
    json!({
        "target": target,
        "account": {
            "id": "acc_test",
            "variant": "cn",
            "nickname": "测试账号",
            "accessToken": token,
            "refreshToken": "refresh-token-for-tests",
            "expiresAt": 1_800_000_000_000_i64,
            "raw": {
                "account": {"uid": "uid-abcdef1234", "nickname": "测试账号"},
                "auth": {"accessToken": token, "domain": "www.codebuddy.cn"}
            }
        },
        "options": { "restart": false }
    })
}

fn open_gate_runner(outcome: Result<Value, RunError>) -> Arc<TestRunner> {
    let runner = TestRunner::new(Gate::default(), outcome);
    runner.gate.open();
    Arc::new(runner)
}

/// 反复提交直到被接受：前一个任务可能刚结束、闸门尚未释放（409 属正常竞争）。
async fn post_switch_until_accepted(app: &Router, body: Value) -> (StatusCode, Value) {
    let mut last = (StatusCode::CONFLICT, Value::Null);
    for _ in 0..200 {
        let (status, payload) = send(app, post_switch(body.clone())).await;
        if status == StatusCode::ACCEPTED {
            return (status, payload);
        }
        last = (status, payload);
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    last
}

/// 轮询任务直到结束（避免依赖固定 sleep 时长）。
async fn wait_for_finish(app: &Router, job_id: &str) -> Value {
    for _ in 0..500 {
        let (status, job) = send(app, get(&format!("/jobs/{job_id}"))).await;
        assert_eq!(status, StatusCode::OK);
        if job["status"] == "done" || job["status"] == "error" {
            return job;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    panic!("任务 {job_id} 未在预期时间内结束");
}

// ---------------------------------------------------------------------------
// 用例
// ---------------------------------------------------------------------------

#[tokio::test]
async fn health_returns_ok_and_core_version() {
    let app = app(
        Arc::new(FakeProbe),
        open_gate_runner(Ok(json!({"ok": true}))),
    );
    let (status, body) = send(&app, get("/health")).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], true);
    assert_eq!(body["coreVersion"], ofa_sidecar::CORE_VERSION);
    assert!(!body["coreVersion"].as_str().unwrap().is_empty());
}

#[tokio::test]
async fn clients_returns_five_targets_with_contract_keys() {
    let app = app(
        Arc::new(FakeProbe),
        open_gate_runner(Ok(json!({"ok": true}))),
    );
    let (status, body) = send(&app, get("/clients")).await;
    assert_eq!(status, StatusCode::OK);
    let clients = body["clients"].as_array().expect("clients 应是数组");
    assert_eq!(clients.len(), 5);
    let targets: Vec<&str> = clients
        .iter()
        .map(|client| client["target"].as_str().unwrap())
        .collect();
    assert_eq!(
        targets,
        vec!["workbuddy", "ide", "cli", "vscode", "jetbrains"]
    );
    for item in clients {
        assert!(item.get("installed").is_some(), "{item}");
        assert!(item.get("running").is_some(), "{item}");
        assert!(item.get("accountId").is_some(), "契约要求 accountId: {item}");
        assert!(item.get("supported").is_some(), "{item}");
    }
    assert_eq!(body["probedAt"], "2026-01-02T03:04:05+08:00");
}

#[tokio::test]
async fn switch_rejects_bad_bodies_and_unsupported_targets() {
    let app = app(
        Arc::new(FakeProbe),
        open_gate_runner(Ok(json!({"ok": true}))),
    );

    // 非 JSON
    let bad = Request::builder()
        .method("POST")
        .uri("/switch")
        .header("content-type", "application/json")
        .body(Body::from("not-json"))
        .unwrap();
    let (status, body) = send(&app, bad).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "invalid_request");

    // 缺 accessToken
    let (status, body) = send(
        &app,
        post_switch(json!({"target": "workbuddy", "account": {"id": "a"}})),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "invalid_request");
    assert!(body["error"]["message"]
        .as_str()
        .unwrap()
        .contains("accessToken"));

    // 未知 target
    let (status, body) = send(
        &app,
        post_switch(json!({"target": "unknown", "account": {"id": "a", "accessToken": "t"}})),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "invalid_request");

    // 未实现的 target：只在当前平台未实现时校验（Windows 上五端都已实现）
    for target in ["ide", "vscode", "jetbrains", "all"] {
        let implemented = ofa_sidecar::Target::parse(target)
            .map(|parsed| parsed.implemented())
            .unwrap_or(false);
        if implemented {
            let (status, body) =
                post_switch_until_accepted(&app, switch_body(target, "token-value-1234")).await;
            assert_eq!(status, StatusCode::ACCEPTED, "{target} 应被接受");
            assert!(body["jobId"].as_str().unwrap().starts_with("job_"));
        } else {
            let (status, body) = send(&app, post_switch(switch_body(target, "token-value-1234"))).await;
            assert_eq!(status, StatusCode::BAD_REQUEST, "{target}");
            assert_eq!(body["error"]["code"], "not_supported", "{target}");
            assert!(body["error"]["message"].as_str().unwrap().contains(target));
        }
    }
}

#[tokio::test]
async fn second_switch_conflicts_with_409_until_first_finishes() {
    let gate = Gate::default();
    let runner = Arc::new(TestRunner::new(
        gate.clone(),
        Ok(json!({"ok": true, "target": "workbuddy", "authFile": "C:/tmp/auth.info"})),
    ));
    let app = app(Arc::new(FakeProbe), runner.clone());

    let (status, body) = send(
        &app,
        post_switch(switch_body("workbuddy", "token-value-1234")),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let job_id = body["jobId"].as_str().expect("必须返回 jobId").to_string();
    assert!(job_id.starts_with("job_"));

    // 第二个请求在第一个未结束时必须 409，且带上占用中的 jobId。
    let (status, body) = send(
        &app,
        post_switch(switch_body("workbuddy", "token-value-5678")),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(body["error"]["code"], "switch_in_progress");
    assert_eq!(body["error"]["details"]["jobId"], job_id.as_str());

    // 第一个任务此时仍在执行。
    let (status, job) = send(&app, get(&format!("/jobs/{job_id}"))).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(job["type"], "switch.run");
    assert!(job["status"] == "running" || job["status"] == "queued", "{job}");

    gate.open();
    let job = wait_for_finish(&app, &job_id).await;
    assert_eq!(job["status"], "done");
    assert_eq!(job["progress"], 100);
    assert_eq!(job["result"]["authFile"], "C:/tmp/auth.info");
    assert_eq!(runner.calls.load(Ordering::SeqCst), 1);

    // 结束后闸门释放，可以再次切号。
    let (status, body) = send(
        &app,
        post_switch(switch_body("workbuddy", "token-value-9012")),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    assert_ne!(body["jobId"].as_str().unwrap(), job_id);
}

#[tokio::test]
async fn failing_switch_reports_structured_error_without_tokens() {
    let token = "super-secret-access-token-42";
    let runner = open_gate_runner(Err(
        RunError::io_error(format!("写入登录态失败：发往上游的 token={token} 被拒绝"))
            .with_details(json!({"stage": "write_auth_file", "attemptToken": token})),
    ));
    let app = app(Arc::new(FakeProbe), runner);

    let (status, body) = send(&app, post_switch(switch_body("workbuddy", token))).await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let job_id = body["jobId"].as_str().unwrap().to_string();

    let job = wait_for_finish(&app, &job_id).await;
    assert_eq!(job["status"], "error");
    assert_eq!(job["error"]["code"], "io_error");
    assert_eq!(job["error"]["details"]["stage"], "write_auth_file");
    assert!(
        job["error"]["message"]
            .as_str()
            .unwrap()
            .contains("<redacted>"),
        "错误文案必须脱敏：{job}"
    );

    // 整个任务对象不得出现任何凭据。
    let serialized = job.to_string();
    for secret in [token, "refresh-token-for-tests"] {
        assert!(
            !serialized.contains(secret),
            "任务对象泄漏了凭据 {secret}: {serialized}"
        );
    }
    assert_eq!(job["result"], json!({}), "失败任务不应带成功结果");
}

#[tokio::test]
async fn logs_never_contain_tokens() {
    // 捕获日志输出：日志里出现凭据即视为失败（验收项）。
    let captured: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
    let sink = captured.clone();
    ofa_sidecar::logging::install_sink(move |line| {
        if let Ok(mut buffer) = sink.lock() {
            buffer.push(line.to_string());
        }
    });

    let token = "log-leak-check-token-77";
    let runner = open_gate_runner(Err(
        RunError::io_error(format!("写入失败：上游拒绝了 token={token}"))
            .with_details(json!({"token": token})),
    ));
    let app = app(Arc::new(FakeProbe), runner);
    let (status, body) = send(&app, post_switch(switch_body("workbuddy", token))).await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let job_id = body["jobId"].as_str().unwrap().to_string();
    let job = wait_for_finish(&app, &job_id).await;
    assert_eq!(job["status"], "error");

    let lines = captured.lock().expect("日志缓冲").clone();
    assert!(
        lines.iter().any(|line| line.contains(&job_id)),
        "应捕获到该任务的日志行：{lines:?}"
    );
    assert!(
        !lines.iter().any(|line| line.contains(token)),
        "日志泄漏了凭据：{lines:?}"
    );
    assert!(
        lines.iter().any(|line| line.contains("<redacted>")),
        "日志应出现脱敏占位符：{lines:?}"
    );
}

#[tokio::test]
async fn unknown_job_returns_404() {
    let app = app(
        Arc::new(FakeProbe),
        open_gate_runner(Ok(json!({"ok": true}))),
    );
    let (status, body) = send(&app, get("/jobs/job_missing")).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "job_not_found");

    let (status, body) = send(&app, get("/nope")).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["error"]["code"], "not_found");
}

#[tokio::test]
async fn switch_requires_loopback_style_json_content_type() {
    // 缺少 JSON content-type 时，axum 的 Json 提取器会拒绝；必须转成统一错误体。
    let app = app(
        Arc::new(FakeProbe),
        open_gate_runner(Ok(json!({"ok": true}))),
    );
    let request = Request::builder()
        .method("POST")
        .uri("/switch")
        .body(Body::from(switch_body("workbuddy", "token-value-1234").to_string()))
        .unwrap();
    let (status, body) = send(&app, request).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(body["error"]["code"], "invalid_request");
}
