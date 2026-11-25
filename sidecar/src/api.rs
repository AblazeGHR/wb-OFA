//! HTTP 层（`API_CONTRACT.md` §6 sidecar 内部契约）。
//!
//! 只绑 `127.0.0.1`，仅主服务调用：
//! - `GET /health`
//! - `GET /clients`
//! - `POST /switch`（202 + `jobId`；冲突 409）
//! - `GET /jobs/{id}`

use std::sync::Arc;

use axum::extract::rejection::JsonRejection;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};

use crate::error::{code, ApiError};
use crate::jobs::{Job, JobRuntime};
use crate::logging;
use crate::model::{SwitchInput, SwitchRequest};
use crate::probe::{ClientsProbe, DefaultProbe};
use crate::switch::CoreRunner;
use crate::CORE_VERSION;

/// 服务状态（克隆廉价：内部全是 `Arc`）。
#[derive(Clone)]
pub struct AppState {
    pub runtime: Arc<JobRuntime>,
    pub probe: Arc<dyn ClientsProbe>,
}

impl AppState {
    /// 生产组合：真实探测器 + core 执行器。
    pub fn production() -> Self {
        Self {
            runtime: Arc::new(JobRuntime::new(Arc::new(CoreRunner::new()))),
            probe: Arc::new(DefaultProbe),
        }
    }

    /// 自定义组合（测试注入假探测器 / 假执行器）。
    pub fn with_parts(probe: Arc<dyn ClientsProbe>, runner: Arc<dyn crate::switch::SwitchRunner>) -> Self {
        Self {
            runtime: Arc::new(JobRuntime::new(runner)),
            probe,
        }
    }
}

/// 构造路由。
pub fn router(state: AppState) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/clients", get(clients))
        .route("/switch", post(start_switch))
        .route("/jobs/:id", get(get_job))
        .fallback(not_found)
        .with_state(state)
}

async fn health() -> Json<Value> {
    Json(json!({ "ok": true, "coreVersion": CORE_VERSION }))
}

async fn clients(State(state): State<AppState>) -> Result<Json<Value>, ApiError> {
    let probe = state.probe.clone();
    let report = tokio::task::spawn_blocking(move || probe.probe())
        .await
        .map_err(|error| ApiError::internal(format!("客户端探测异常终止：{error}")))?;
    serde_json::to_value(report)
        .map(Json)
        .map_err(|error| ApiError::internal(format!("探测器返回了无法序列化的结果：{error}")))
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

async fn not_found() -> ApiError {
    ApiError::new(StatusCode::NOT_FOUND, code::NOT_FOUND, "接口不存在")
}
