//! `/clients` 的「当前账号」字段（`accounts`）：鉴权门控与响应形态。
//!
//! 全部注入假探测器：不碰真实客户端，也不写任何客户端文件。

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;

use axum::body::{to_bytes, Body};
use axum::http::{Request, StatusCode};
use axum::Router;
use serde_json::{json, Value};
use tower::ServiceExt;

use ofa_sidecar::model::uid_hash;
use ofa_sidecar::probe::{AccountTag, ClientInfo, ClientsProbe, ClientsReport};
use ofa_sidecar::security::SecurityConfig;
use ofa_sidecar::{router, AppState, RunError, SwitchInput, SwitchRunner};

/// 假 uid：只出现在测试夹具里，用来断言响应不含明文。
const PLAIN_UID: &str = "uid-plain-8f3c2b1a";
const TOKEN: &str = "test-sidecar-token";

struct NoopRunner;

impl SwitchRunner for NoopRunner {
    fn name(&self) -> &'static str {
        "noop"
    }

    fn run(&self, _input: &SwitchInput, _progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
        Err(RunError::not_supported("测试不执行切号"))
    }
}

#[derive(Clone, Default)]
struct RecordingProbe {
    calls: Arc<AtomicUsize>,
    last_flag: Arc<AtomicBool>,
}

impl ClientsProbe for RecordingProbe {
    fn probe(&self, include_accounts: bool) -> ClientsReport {
        self.calls.fetch_add(1, Ordering::SeqCst);
        self.last_flag.store(include_accounts, Ordering::SeqCst);
        ClientsReport {
            clients: vec![ClientInfo {
                target: "workbuddy",
                installed: true,
                running: false,
                running_known: true,
                account_id: None,
                accounts: if include_accounts {
                    vec![AccountTag {
                        variant: "cn",
                        uid_hash: uid_hash("cn", PLAIN_UID),
                    }]
                } else {
                    Vec::new()
                },
                version: None,
                supported: true,
                detail: json!({ "fake": true }),
            }],
            probed_at: "2026-01-01T00:00:00+08:00".to_string(),
        }
    }
}

fn app_with(probe: RecordingProbe, security: SecurityConfig) -> Router {
    let state = AppState::with_parts(Arc::new(probe), Arc::new(NoopRunner))
        .with_security(Arc::new(security));
    router(state)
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
    let value = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, value)
}

#[tokio::test]
async fn accounts_are_returned_only_after_token_auth() {
    let probe = RecordingProbe::default();

    // 未启用鉴权：探测器拿到 include_accounts=false，响应里 accounts 恒为空。
    let app = app_with(probe.clone(), SecurityConfig::permissive());
    let (status, body) = get(&app, "/clients", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["clients"][0]["accounts"], json!([]));
    assert!(
        !probe.last_flag.load(Ordering::SeqCst),
        "未启用鉴权时不应读本地账号"
    );

    // 启用鉴权：带正确 token 后才有账号指纹。
    let app = app_with(
        probe.clone(),
        SecurityConfig::permissive().with_token(TOKEN),
    );
    let (status, body) = get(&app, "/clients", Some(TOKEN)).await;
    assert_eq!(status, StatusCode::OK);
    let accounts = body["clients"][0]["accounts"]
        .as_array()
        .expect("accounts 必须是数组");
    assert_eq!(accounts.len(), 1);
    assert_eq!(accounts[0]["variant"], "cn");
    assert_eq!(accounts[0]["uidHash"], uid_hash("cn", PLAIN_UID));
    assert!(probe.last_flag.load(Ordering::SeqCst));
}

#[tokio::test]
async fn accounts_response_never_contains_the_plain_uid() {
    let app = app_with(
        RecordingProbe::default(),
        SecurityConfig::permissive().with_token(TOKEN),
    );
    let (status, body) = get(&app, "/clients", Some(TOKEN)).await;
    assert_eq!(status, StatusCode::OK);

    let text = body.to_string();
    assert!(text.contains("\"uidHash\""), "{text}");
    assert!(!text.contains(PLAIN_UID), "响应不得出现完整 uid：{text}");
    // 兼容字段保持 null（客户端本地 uid 无法映射到 OFA 账号 id）。
    assert_eq!(body["clients"][0]["accountId"], Value::Null);
}

#[tokio::test]
async fn clients_requires_a_token_before_probing() {
    let probe = RecordingProbe::default();
    let app = app_with(
        probe.clone(),
        SecurityConfig::permissive().with_token(TOKEN),
    );

    for token in [None, Some("wrong-token")] {
        let (status, body) = get(&app, "/clients", token).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED, "{token:?}");
        assert_eq!(body["error"]["code"], "unauthorized");
    }
    assert_eq!(
        probe.calls.load(Ordering::SeqCst),
        0,
        "鉴权失败不应触发探测（也就不可能读到 uid）"
    );
}

#[tokio::test]
async fn health_stays_open_and_carries_no_account_data() {
    let app = app_with(
        RecordingProbe::default(),
        SecurityConfig::permissive().with_token(TOKEN),
    );
    let (status, body) = get(&app, "/health", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], true);
    assert!(body.get("clients").is_none());
    assert!(body.get("accounts").is_none());
}
