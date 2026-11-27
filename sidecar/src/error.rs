//! 统一错误体：`{"error":{"code":"...","message":"...","details":{}}}`。
//!
//! 与 `docs/API_CONTRACT.md` §7 的错误码表对齐；状态码语义化（400/404/409/500）。

use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde_json::{json, Value};

use crate::logging;

/// 错误码常量（唯一构造点，避免各处手写字符串漂移）。
pub mod code {
    pub const INVALID_REQUEST: &str = "invalid_request";
    pub const NOT_SUPPORTED: &str = "not_supported";
    pub const SWITCH_IN_PROGRESS: &str = "switch_in_progress";
    pub const JOB_NOT_FOUND: &str = "job_not_found";
    pub const SESSION_NOT_FOUND: &str = "session_not_found";
    pub const COPY_IN_PROGRESS: &str = "session_copy_in_progress";
    pub const SYNC_IN_PROGRESS: &str = "session_sync_in_progress";
    pub const CLIENT_NOT_INSTALLED: &str = "client_not_installed";
    pub const CLIENT_STATE_ERROR: &str = "client_state_error";
    pub const CLIENT_RUNNING: &str = "client_running";
    pub const LOGOUT_FAILED: &str = "logout_failed";
    pub const PROCESS_ERROR: &str = "process_error";
    pub const IO_ERROR: &str = "io_error";
    pub const INTERNAL_ERROR: &str = "internal_error";
    pub const NOT_FOUND: &str = "not_found";
    pub const UNAUTHORIZED: &str = "unauthorized";
}

/// sidecar 对外错误。
#[derive(Debug, Clone)]
pub struct ApiError {
    pub status: StatusCode,
    pub code: &'static str,
    pub message: String,
    pub details: Value,
}

impl ApiError {
    pub fn new(status: StatusCode, code: &'static str, message: impl Into<String>) -> Self {
        Self {
            status,
            code,
            message: message.into(),
            details: json!({}),
        }
    }

    pub fn with_details(mut self, details: Value) -> Self {
        self.details = details;
        self
    }

    pub fn unauthorized() -> Self {
        Self::new(
            StatusCode::UNAUTHORIZED,
            code::UNAUTHORIZED,
            "缺少或错误的 X-OFA-Sidecar-Token",
        )
    }

    pub fn invalid_request(message: impl Into<String>) -> Self {
        Self::new(StatusCode::BAD_REQUEST, code::INVALID_REQUEST, message)
    }

    pub fn not_supported(message: impl Into<String>) -> Self {
        Self::new(StatusCode::BAD_REQUEST, code::NOT_SUPPORTED, message)
    }

    pub fn switch_in_progress(current_job: Option<String>) -> Self {
        Self::new(
            StatusCode::CONFLICT,
            code::SWITCH_IN_PROGRESS,
            "已有切换任务在执行，请等待其结束后重试",
        )
        .with_details(json!({ "jobId": current_job }))
    }

    pub fn copy_in_progress(current_job: Option<String>) -> Self {
        Self::new(
            StatusCode::CONFLICT,
            code::COPY_IN_PROGRESS,
            "已有客户端变更任务（切号或会话复制）在执行，请等待其结束后重试",
        )
        .with_details(json!({ "jobId": current_job }))
    }

    /// 客户端变更任务（切号 / 会话复制 / 会话同步）已占用的通用 409。
    pub fn client_busy(code: &'static str, current_job: Option<String>) -> Self {
        Self::new(
            StatusCode::CONFLICT,
            code,
            "已有客户端变更任务在执行，请等待其结束后重试",
        )
        .with_details(json!({ "jobId": current_job }))
    }

    pub fn job_not_found(job_id: &str) -> Self {
        Self::new(
            StatusCode::NOT_FOUND,
            code::JOB_NOT_FOUND,
            format!("任务不存在: {job_id}"),
        )
    }

    pub fn internal(message: impl Into<String>) -> Self {
        Self::new(
            StatusCode::INTERNAL_SERVER_ERROR,
            code::INTERNAL_ERROR,
            message,
        )
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        // 出口统一洗两件事：凭据（上游错误串可能带 token）与绝对路径（不泄露路径全名）。
        let body = json!({
            "error": {
                "code": self.code,
                "message": crate::security::mask_paths(&logging::redact(&self.message)),
                "details": crate::security::mask_paths_in_json(
                    &logging::redact_json(&self.details)
                ),
            }
        });
        (self.status, Json(body)).into_response()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn api_error_status_mapping_matches_contract() {
        assert_eq!(
            ApiError::invalid_request("x").status,
            StatusCode::BAD_REQUEST
        );
        assert_eq!(ApiError::not_supported("x").status, StatusCode::BAD_REQUEST);
        assert_eq!(
            ApiError::switch_in_progress(Some("job_1".into())).status,
            StatusCode::CONFLICT
        );
        assert_eq!(
            ApiError::job_not_found("job_1").status,
            StatusCode::NOT_FOUND
        );
    }

    #[test]
    fn switch_in_progress_carries_current_job_id() {
        let error = ApiError::switch_in_progress(Some("job_x".into()));
        assert_eq!(error.details["jobId"], "job_x");
        assert_eq!(error.code, code::SWITCH_IN_PROGRESS);
    }
}
