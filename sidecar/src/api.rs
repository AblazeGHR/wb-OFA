//! HTTP 层（`API_CONTRACT.md` §6 sidecar 内部契约）。
//!
//! 只绑 `127.0.0.1`，仅主服务调用：
//! - `GET /health`
//! - `GET /clients`、`GET /clients/{target}`（单端探测，首屏逐端刷新不被最慢端拖住）
//! - `POST /switch`（202 + `jobId`；冲突 409）
//! - `GET /jobs/{id}`
//! - `GET /sessions`、`POST /sessions/copy`、`GET /sessions/{client}/{id}`（会话第一片）
//! - `POST /sessions/sync`（关联同步原语，同步返回判定结果）
//! - `POST /logout`（退出某一客户端的本机登录态；与 `/clients` 同一套鉴权）

use std::sync::Arc;

use axum::extract::rejection::JsonRejection;
use axum::extract::{Path, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};

use crate::error::{code, ApiError};
use crate::jobs::{Job, JobRuntime};
use crate::logging;
use crate::logout::{LogoutRequest, LogoutRunner, RealLogoutRunner};
use crate::model::{SwitchInput, SwitchRequest, Target};
use crate::probe::{ClientInfo, ClientsProbe, DefaultProbe};
use crate::security::{self, SecurityConfig};
use crate::sessions::sync::{self as session_sync, LinkCopy, SessionLink, SyncRequest};
use crate::sessions::{self, AccountRef, Client as SessionClient, CopyRequest, CopyRunner};
use crate::switch::CoreRunner;
use crate::CORE_VERSION;

/// 服务状态（克隆廉价：内部全是 `Arc`）。
#[derive(Clone)]
pub struct AppState {
    pub runtime: Arc<JobRuntime>,
    pub probe: Arc<dyn ClientsProbe>,
    /// 可选鉴权 + roots 策略（生产从环境变量读；测试可直接构造）。
    pub security: Arc<SecurityConfig>,
    /// 退出登录执行器（测试注入假实现验证状态码映射）。
    pub logout: Arc<dyn LogoutRunner>,
}

impl AppState {
    /// 生产组合：真实探测器 + core 执行器 + 环境变量里的安全配置。
    pub fn production() -> Self {
        Self {
            runtime: Arc::new(JobRuntime::new(Arc::new(CoreRunner::new()))),
            probe: Arc::new(DefaultProbe),
            security: security::production_config(),
            logout: Arc::new(RealLogoutRunner),
        }
    }

    /// 自定义组合（测试注入假探测器 / 假执行器）。
    pub fn with_parts(
        probe: Arc<dyn ClientsProbe>,
        runner: Arc<dyn crate::switch::SwitchRunner>,
    ) -> Self {
        Self {
            runtime: Arc::new(JobRuntime::new(runner)),
            probe,
            security: Arc::new(SecurityConfig::permissive()),
            logout: Arc::new(RealLogoutRunner),
        }
    }

    /// 再加一个假会话复制执行器（会话相关测试用）。
    pub fn with_runners(
        probe: Arc<dyn ClientsProbe>,
        runner: Arc<dyn crate::switch::SwitchRunner>,
        copy_runner: Arc<dyn CopyRunner>,
    ) -> Self {
        Self {
            runtime: Arc::new(JobRuntime::with_runners(runner, copy_runner)),
            probe,
            security: Arc::new(SecurityConfig::permissive()),
            logout: Arc::new(RealLogoutRunner),
        }
    }

    /// 覆盖安全配置（测试鉴权 / roots 策略）。
    pub fn with_security(mut self, security: Arc<SecurityConfig>) -> Self {
        self.security = security;
        self
    }

    /// 覆盖退出登录执行器（测试）。
    pub fn with_logout_runner(mut self, logout: Arc<dyn LogoutRunner>) -> Self {
        self.logout = logout;
        self
    }
}

/// 构造路由。
pub fn router(state: AppState) -> Router {
    let security = state.security.clone();
    Router::new()
        .route("/health", get(health))
        .route("/clients", get(clients))
        .route("/clients/:target", get(client_one))
        .route("/switch", post(start_switch))
        .route("/jobs/:id", get(get_job))
        .route("/sessions", get(list_sessions))
        .route("/sessions/copy", post(copy_sessions))
        .route("/sessions/:client/:session_id", get(session_detail))
        .route("/sessions/sync", post(sync_sessions))
        .route("/logout", post(logout_client))
        .fallback(not_found)
        .with_state(state)
        // 鉴权在路由层统一处理：`GET /health` 永远放行，其余端点按配置校验 token。
        .layer(axum::middleware::from_fn_with_state(
            security,
            require_token,
        ))
}

/// 可选鉴权中间件：未配置 token 时等价于不挂载（本地开发）。
async fn require_token(
    State(security): State<Arc<SecurityConfig>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Result<Response, ApiError> {
    let Some(expected) = security.token() else {
        return Ok(next.run(request).await);
    };
    // 健康检查是主服务探活用的，不要求鉴权（也避免它自己成为被探测面）。
    if request.uri().path() == "/health" {
        return Ok(next.run(request).await);
    }
    let provided = request
        .headers()
        .get(security::token_header())
        .and_then(|value| value.to_str().ok())
        .unwrap_or("");
    if !security::constant_time_eq(expected, provided) {
        logging::warn(&format!(
            "拒绝未授权请求：{} {}",
            request.method(),
            request.uri().path()
        ));
        return Err(ApiError::unauthorized());
    }
    Ok(next.run(request).await)
}

async fn health() -> Json<Value> {
    Json(json!({ "ok": true, "coreVersion": CORE_VERSION }))
}

async fn clients(State(state): State<AppState>) -> Result<Json<Value>, ApiError> {
    // 账号指纹只在「已启用鉴权」时返回：未启用时任何本机进程都能读 /clients，
    // 等于把「哪个账号在哪个客户端登录」白送出去。
    let include_accounts = state.security.auth_enabled();
    let probe = state.probe.clone();
    let report = tokio::task::spawn_blocking(move || probe.probe(include_accounts))
        .await
        .map_err(|error| ApiError::internal(format!("客户端探测异常终止：{error}")))?;
    serde_json::to_value(report)
        .map(Json)
        .map_err(|error| ApiError::internal(format!("探测器返回了无法序列化的结果：{error}")))
}

/// `POST /logout`：清掉某一客户端本机的登录态（不删 OFA 账号、不读 token 明文）。
async fn logout_client(
    State(state): State<AppState>,
    payload: Result<Json<LogoutRequest>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(request) = payload.map_err(|rejection| {
        ApiError::invalid_request(format!("请求体解析失败：{}", rejection.body_text()))
    })?;
    let target = request.target.clone();
    let variant = request.variant.clone();
    let runner = state.logout.clone();
    let outcome = tokio::task::spawn_blocking(move || runner.run(request))
        .await
        .map_err(|error| ApiError::internal(format!("退出登录异常终止：{error}")))?
        .map_err(run_error_to_api)?;
    logging::info(&format!(
        "POST /logout target={} variant={} cleared={}",
        outcome
            .get("target")
            .and_then(Value::as_str)
            .unwrap_or(target.as_str()),
        outcome
            .get("variant")
            .and_then(Value::as_str)
            .or(variant.as_deref())
            .unwrap_or("-"),
        outcome.get("cleared").and_then(Value::as_bool).unwrap_or(false)
    ));
    Ok(Json(outcome))
}

/// `GET /clients/{target}`：只探一端，响应就是 `/clients.clients[i]` 的同形对象。
async fn client_one(
    State(state): State<AppState>,
    Path(target): Path<String>,
) -> Result<Json<Value>, ApiError> {
    let Some(parsed) = Target::parse(&target).filter(|parsed| *parsed != Target::All) else {
        return Err(unknown_client_target(&target));
    };
    let canonical = parsed.as_str();
    let include_accounts = state.security.auth_enabled();
    let probe = state.probe.clone();
    let info = tokio::task::spawn_blocking(move || {
        // 与 /clients 一致：探测异常降级成 unavailable，不让单个客户端把首屏变成 500。
        match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            probe.probe_one(canonical, include_accounts)
        })) {
            Ok(Some(info)) => Some(info),
            Ok(None) => None,
            Err(_) => {
                logging::warn(&format!("探测 {canonical} 时发生异常，按不可用处理"));
                Some(ClientInfo::unavailable(canonical, "探测过程异常"))
            }
        }
    })
    .await
    .map_err(|error| ApiError::internal(format!("客户端探测异常终止：{error}")))?
    .ok_or_else(|| unknown_client_target(&target))?;
    serde_json::to_value(info)
        .map(Json)
        .map_err(|error| ApiError::internal(format!("探测器返回了无法序列化的结果：{error}")))
}

fn unknown_client_target(raw: &str) -> ApiError {
    ApiError::invalid_request(format!(
        "未知 target: {}（支持 workbuddy/ide/cli/vscode/jetbrains）",
        raw.trim()
    ))
}

async fn start_switch(
    State(state): State<AppState>,
    payload: Result<Json<SwitchRequest>, JsonRejection>,
) -> Result<Response, ApiError> {
    let Json(request) = payload.map_err(|rejection| {
        ApiError::invalid_request(format!("请求体解析失败：{}", rejection.body_text()))
    })?;
    let input = SwitchInput::from_request(request).map_err(|(error_code, message)| {
        if error_code == code::NOT_SUPPORTED {
            ApiError::not_supported(message)
        } else {
            ApiError::invalid_request(message)
        }
    })?;

    let job = state.runtime.start_switch(input)?;
    logging::info(&format!(
        "POST /switch target={} 已排队 job={}",
        job.target, job.id
    ));
    Ok((StatusCode::ACCEPTED, Json(json!({ "jobId": job.id }))).into_response())
}

async fn get_job(
    State(state): State<AppState>,
    Path(job_id): Path<String>,
) -> Result<Json<Job>, ApiError> {
    state
        .runtime
        .job(&job_id)
        .map(Json)
        .ok_or_else(|| ApiError::job_not_found(&job_id))
}

// ---------------------------------------------------------------------------
// 会话（第一片：workbuddy + ide）
// ---------------------------------------------------------------------------

/// `GET /sessions` 与 `GET /sessions/{client}/{id}` 的查询参数。
///
/// `roots` 用 `;` 或 `,` 分隔多条候选数据根（测试沙箱 / 非标准安装）；
/// 为空时按客户端默认解析（WorkBuddy 用档位数据根，IDE 用
/// `%LOCALAPPDATA%\CodeBuddyExtension\Data`）。
#[derive(Debug, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct SessionsQuery {
    #[serde(default)]
    client: Option<String>,
    #[serde(default)]
    account_id: Option<String>,
    #[serde(default)]
    uid: Option<String>,
    #[serde(default)]
    variant: Option<String>,
    #[serde(default)]
    roots: Option<String>,
}

/// `POST /sessions/copy` 的请求体。
///
/// sidecar 没有账号库，因此除契约里的 `fromAccountId` / `toAccountId` 外，
/// 还需要主服务通过 `fromAccount` / `toAccount` 补上**客户端侧身份**（`uid` + `variant`）。
#[derive(Debug, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct CopyBody {
    client: String,
    from_account_id: String,
    to_account_id: String,
    session_ids: Vec<String>,
    #[serde(default)]
    options: CopyOptionsBody,
    #[serde(default)]
    from_account: Option<AccountRefBody>,
    #[serde(default)]
    to_account: Option<AccountRefBody>,
    #[serde(default)]
    roots: Vec<String>,
}

#[derive(Debug, Default, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct CopyOptionsBody {
    #[serde(default)]
    restart: Option<bool>,
}

#[derive(Debug, Default, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct AccountRefBody {
    #[serde(default)]
    uid: Option<String>,
    #[serde(default)]
    variant: Option<String>,
}

fn split_roots(raw: Option<&str>) -> Vec<std::path::PathBuf> {
    raw.map(|text| {
        text.split([';', ','])
            .map(str::trim)
            .filter(|part| !part.is_empty())
            .map(std::path::PathBuf::from)
            .collect::<Vec<_>>()
    })
    .unwrap_or_default()
}

async fn list_sessions(
    State(state): State<AppState>,
    Query(query): Query<SessionsQuery>,
) -> Result<Json<Value>, ApiError> {
    let client = parse_client(query.client.as_deref())?;
    let account = account_ref(&query)?;
    let roots = split_roots(query.roots.as_deref());
    // roots 必须落在用户目录（或显式放行的前缀）内：越界直接 400，不落到任何文件操作。
    state.security.validate_roots(&roots)?;
    let payload = tokio::task::spawn_blocking(move || sessions::list(client, &account, &roots))
        .await
        .map_err(|error| ApiError::internal(format!("会话枚举异常终止：{error}")))?
        .map_err(run_error_to_api)?;
    Ok(Json(payload))
}

async fn session_detail(
    State(state): State<AppState>,
    Path((client, session_id)): Path<(String, String)>,
    Query(query): Query<SessionsQuery>,
) -> Result<Json<Value>, ApiError> {
    let client = parse_client(Some(&client))?;
    let account = account_ref(&query)?;
    let roots = split_roots(query.roots.as_deref());
    state.security.validate_roots(&roots)?;
    let payload = tokio::task::spawn_blocking(move || {
        sessions::detail(client, &account, &session_id, &roots)
    })
    .await
    .map_err(|error| ApiError::internal(format!("会话详情异常终止：{error}")))?
    .map_err(run_error_to_api)?;
    Ok(Json(payload))
}

async fn copy_sessions(
    State(state): State<AppState>,
    payload: Result<Json<CopyBody>, JsonRejection>,
) -> Result<Response, ApiError> {
    let Json(body) = payload.map_err(|rejection| {
        ApiError::invalid_request(format!("请求体解析失败：{}", rejection.body_text()))
    })?;
    let client = parse_client(Some(&body.client))?;
    let from_account = body.from_account.unwrap_or_default();
    let to_account = body.to_account.unwrap_or_default();
    let request = CopyRequest {
        client,
        from: AccountRef {
            id: body.from_account_id,
            uid: from_account.uid,
            variant: from_account.variant,
        },
        to: AccountRef {
            id: body.to_account_id,
            uid: to_account.uid,
            variant: to_account.variant,
        },
        session_ids: body.session_ids,
        restart: body.options.restart.unwrap_or(true),
        roots: body
            .roots
            .iter()
            .map(|root| std::path::PathBuf::from(root.trim()))
            .filter(|root| !root.as_os_str().is_empty())
            .collect(),
    };

    state.security.validate_roots(&request.roots)?;
    let job = state.runtime.start_session_copy(request)?;
    logging::info(&format!(
        "POST /sessions/copy client={} 已排队 job={}",
        job.target, job.id
    ));
    Ok((StatusCode::ACCEPTED, Json(json!({ "jobId": job.id }))).into_response())
}

/// `POST /sessions/sync` 的请求体。
#[derive(Debug, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct SyncBody {
    client: String,
    link: LinkBody,
    target_account_id: String,
    #[serde(default)]
    options: SyncOptionsBody,
    #[serde(default)]
    source_account: Option<AccountRefBody>,
    #[serde(default)]
    target_account: Option<AccountRefBody>,
    #[serde(default)]
    roots: Vec<String>,
}

#[derive(Debug, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct LinkBody {
    source_account_id: String,
    source_session_id: String,
    #[serde(default)]
    copies: Vec<LinkCopy>,
}

#[derive(Debug, Default, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct SyncOptionsBody {
    #[serde(default)]
    overwrite: Option<bool>,
}

async fn sync_sessions(
    State(state): State<AppState>,
    payload: Result<Json<SyncBody>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = payload.map_err(|rejection| {
        ApiError::invalid_request(format!("请求体解析失败：{}", rejection.body_text()))
    })?;
    let client = parse_client(Some(&body.client))?;
    let source_account = body.source_account.unwrap_or_default();
    let target_account = body.target_account.unwrap_or_default();
    let source_account_id = body.link.source_account_id.clone();
    let target_account_id = body.target_account_id.clone();
    let request = SyncRequest {
        client,
        link: SessionLink {
            source_account_id: source_account_id.clone(),
            source_session_id: body.link.source_session_id,
            copies: body.link.copies,
        },
        target_account_id: target_account_id.clone(),
        overwrite: body.options.overwrite.unwrap_or(false),
        source: AccountRef {
            id: source_account_id,
            uid: source_account.uid,
            variant: source_account.variant,
        },
        target: AccountRef {
            id: target_account_id,
            uid: target_account.uid,
            variant: target_account.variant,
        },
        roots: body
            .roots
            .iter()
            .map(|root| std::path::PathBuf::from(root.trim()))
            .filter(|root| !root.as_os_str().is_empty())
            .collect(),
    };
    // 先校验参数（400），再抢闸门（409）：参数错的请求不该抢到锁、也不该冒充并发冲突。
    state.security.validate_roots(&request.roots)?;
    request.validate().map_err(run_error_to_api)?;
    let _lock = state
        .runtime
        .try_client_lock(code::SYNC_IN_PROGRESS)?;

    let payload = tokio::task::spawn_blocking(move || session_sync::sync(&request))
        .await
        .map_err(|error| ApiError::internal(format!("会话同步异常终止：{error}")))?
        .map_err(run_error_to_api)?;
    Ok(Json(payload))
}

fn parse_client(raw: Option<&str>) -> Result<SessionClient, ApiError> {
    let raw = raw.unwrap_or("").trim();
    SessionClient::parse(raw).ok_or_else(|| {
        ApiError::invalid_request(format!(
            "未知 client: {raw}（本片支持 workbuddy / ide）"
        ))
    })
}

fn account_ref(query: &SessionsQuery) -> Result<AccountRef, ApiError> {
    let id = query
        .account_id
        .clone()
        .map(|id| id.trim().to_string())
        .filter(|id| !id.is_empty())
        .ok_or_else(|| ApiError::invalid_request("accountId 不能为空"))?;
    Ok(AccountRef {
        id,
        uid: query.uid.clone(),
        variant: query.variant.clone(),
    })
}

/// `RunError` → HTTP 错误体（会话读接口是同步的，也要保持同一套错误码与状态码）。
fn run_error_to_api(error: crate::switch::RunError) -> ApiError {
    let status = match error.code {
        code::INVALID_REQUEST | code::NOT_SUPPORTED => StatusCode::BAD_REQUEST,
        code::SESSION_NOT_FOUND => StatusCode::NOT_FOUND,
        code::CLIENT_RUNNING => StatusCode::CONFLICT,
        code::CLIENT_NOT_INSTALLED | code::CLIENT_STATE_ERROR => StatusCode::BAD_REQUEST,
        _ => StatusCode::INTERNAL_SERVER_ERROR,
    };
    ApiError::new(status, error.code, error.message).with_details(error.details)
}

async fn not_found() -> ApiError {
    ApiError::new(StatusCode::NOT_FOUND, code::NOT_FOUND, "接口不存在")
}
