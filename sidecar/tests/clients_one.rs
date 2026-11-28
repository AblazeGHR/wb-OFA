//! `GET /clients/{target}`：单端探测路由（与 `/clients` 同形、同鉴权）。
//!
//! 全部注入假探测器：不碰真实客户端，也不起 `tasklist` 子进程。

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::probe::{ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::security::SecurityConfig;
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

const TOKEN: &str = "clients-one-token";

/// 五端的假数据（版本互不相同，便于确认没有串端）。
const TARGETS: [(&str, &str); 5] = [
    ("workbuddy", "5.5.3"),
    ("ide", "1.2.0"),
    ("cli", "0.9.4"),
    ("vscode", "4.12.39"),
    ("jetbrains", "2025.3"),
];

struct NoopRunner;
impl SwitchRunner for NoopRunner {
    fn name(&self) -> &'static str {
        "noop"
    }
    fn run(&self, _input: &SwitchInput, _progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        Err(RunError::not_supported("测试不执行切号"))
    }
}

fn client(target: &'static str, version: &str) -> ClientInfo {
    ClientInfo {
        target,
        installed: true,
        running: target == "ide",
        running_known: true,
        account_id: None,
        accounts: Vec::new(),
        version: Some(version.to_string()),
        supported: true,
        detail: json!({ "source": "fake" }),
    }
}

#[derive(Clone, Default)]
struct FakeProbe {
    full_calls: Arc<AtomicUsize>,
    one_calls: Arc<AtomicUsize>,
}

impl ClientsProbe for FakeProbe {
    fn probe(&self, _include_accounts: bool) -> ClientsReport {
        self.full_calls.fetch_add(1, Ordering::SeqCst);
        ClientsReport {
            clients: TARGETS
                .iter()
                .map(|(target, version)| client(target, version))
                .collect(),
            probed_at: "2026-01-01T00:00:00+08:00".to_string(),
        }
    }

    fn probe_one(&self, target: &str, _include_accounts: bool) -> Option<ClientInfo> {
        self.one_calls.fetch_add(1, Ordering::SeqCst);
        TARGETS
            .iter()
            .find(|(name, _)| *name == target)
            .map(|(name, version)| client(name, version))
    }
}

/// 探测实现 panic：HTTP 层必须降级成 unavailable，而不是 500。
struct PanicProbe;

impl ClientsProbe for PanicProbe {
    fn probe(&self, _include_accounts: bool) -> ClientsReport {
        ClientsReport {
            clients: Vec::new(),
            probed_at: "2026-01-01T00:00:00+08:00".to_string(),
        }
    }

    fn probe_one(&self, _target: &str, _include_accounts: bool) -> Option<ClientInfo> {
        panic!("模拟探测实现 panic");
    }
}

fn app_with(probe: Arc<dyn ClientsProbe>, security: SecurityConfig) -> Router {
    router(
        AppState::with_parts(probe, Arc::new(NoopRunner))
            .with_security(Arc::new(security)),
    )
}

async fn get(app: &Router, uri: &str, token: Option<&str>) -> (StatusCode, Value) {
    let mut builder = Request::builder().uri(uri);
    if let Some(token) = token {
        builder = builder.header("X-OFA-Sidecar-Token", token);
    }
    let response = app
        .clone()
        .oneshot(builder.body(Body::empty()).expect("构造请求"))
        .await
        .expect("路由应返回响应");
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 1 << 20)
        .await
        .expect("读取响应体");
    (status, serde_json::from_slice(&bytes).unwrap_or(Value::Null))
}

#[tokio::test]
async fn clients_one_matches_the_corresponding_aggregate_entry() {
    let probe = FakeProbe::default();
    let app = app_with(Arc::new(probe.clone()), SecurityConfig::permissive());

    let (status, aggregate) = get(&app, "/clients", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(aggregate["clients"].as_array().unwrap().len(), 5);

    for (target, _) in TARGETS {
        let (status, one) = get(&app, &format!("/clients/{target}"), None).await;
        assert_eq!(status, StatusCode::OK, "{target}");
        assert_eq!(one["target"], target);
        let expected = aggregate["clients"]
            .as_array()
            .unwrap()
            .iter()
            .find(|entry| entry["target"] == target)
            .unwrap_or_else(|| panic!("聚合结果缺少 {target}"));
        assert_eq!(&one, expected, "{target} 的形状必须与 /clients 条目一致");
    }
    assert_eq!(probe.full_calls.load(Ordering::SeqCst), 1);
    assert_eq!(probe.one_calls.load(Ordering::SeqCst), 5);
}

#[tokio::test]
async fn clients_one_rejects_unknown_and_aggregate_targets() {
    let app = app_with(
        Arc::new(FakeProbe::default()),
        SecurityConfig::permissive(),
    );
    for target in ["nope", "all", "codebuddy"] {
        let (status, body) = get(&app, &format!("/clients/{target}"), None).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{target}");
        assert_eq!(body["error"]["code"], "invalid_request", "{target}");
        assert!(
            body["error"]["message"]
                .as_str()
                .unwrap()
                .contains("workbuddy"),
            "错误文案应列出可用 target"
        );
    }
}

#[tokio::test]
async fn clients_one_requires_the_sidecar_token() {
    let probe = FakeProbe::default();
    let app = app_with(
        Arc::new(probe.clone()),
        SecurityConfig::permissive().with_token(TOKEN),
    );

    let (status, body) = get(&app, "/clients/workbuddy", None).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    assert_eq!(body["error"]["code"], "unauthorized");
    assert_eq!(
        probe.one_calls.load(Ordering::SeqCst),
        0,
        "鉴权失败不应触发探测"
    );

    let (status, body) = get(&app, "/clients/workbuddy", Some(TOKEN)).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["target"], "workbuddy");
    assert_eq!(probe.one_calls.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn clients_one_returns_unavailable_instead_of_500_on_panic() {
    let app = app_with(Arc::new(PanicProbe), SecurityConfig::permissive());
    let (status, body) = get(&app, "/clients/vscode", None).await;
    assert_eq!(status, StatusCode::OK, "探测 panic 必须降级为 200");
    assert_eq!(body["target"], "vscode");
    assert_eq!(body["runningKnown"], false);
    assert_eq!(body["supported"], false);
    assert!(body["detail"]["error"].as_str().is_some(), "{body}");
}

#[tokio::test]
async fn clients_one_does_not_touch_the_aggregate_route() {
    // /clients 仍然探全部五端，行为与新增路由互不影响。
    let probe = FakeProbe::default();
    let app = app_with(Arc::new(probe.clone()), SecurityConfig::permissive());
    let (status, body) = get(&app, "/clients", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["clients"].as_array().unwrap().len(), 5);
    assert_eq!(probe.full_calls.load(Ordering::SeqCst), 1);
    assert_eq!(probe.one_calls.load(Ordering::SeqCst), 0);
}
