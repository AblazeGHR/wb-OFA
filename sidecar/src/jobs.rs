//! 任务（Job）存储、客户端变更互斥与执行编排。
//!
//! 两类任务：
//! - `switch.run`：切号（写客户端登录态 / 关重启客户端）；
//! - `session.copy`：会话复制（写客户端会话数据）。
//!
//! 设计约束：
//! - 任务只在内存里，sidecar 重启即清空（`API_CONTRACT.md` §6「sidecar 不持久化」）。
//! - 切号与会话复制**共用一把闸门**：两者都改客户端数据，并发会互相覆盖，冲突统一 409。
//! - 任务进度/结果文案一律过 [`crate::logging::redact`]，避免凭据泄漏到 HTTP 响应。
//! - 核心动作是阻塞调用（文件 IO + 进程等待），因此跑在 `spawn_blocking` 上。

use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use serde::Serialize;
use serde_json::{json, Value};

use crate::error::{code, ApiError};
use crate::logging;
use crate::model::SwitchInput;
use crate::sessions::{self, CopyRequest, CopyRunner, RealCopyRunner};
use crate::switch::{RunError, SwitchRunner};

/// 切号任务类型（与主服务 `Job.type` 对齐）。
pub const JOB_KIND_SWITCH: &str = "switch.run";

/// 内存里保留的任务上限；超出后按创建顺序淘汰已结束的任务。
pub const MAX_JOBS: usize = 256;

/// 任务状态常量。
pub mod status {
    pub const QUEUED: &str = "queued";
    pub const RUNNING: &str = "running";
    pub const DONE: &str = "done";
    pub const ERROR: &str = "error";
}

/// 对外任务对象（`API_CONTRACT.md` §1 Job）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Job {
    pub id: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub status: &'static str,
    pub progress: u32,
    pub total: u32,
    pub message: String,
    pub result: Value,
    pub error: Option<Value>,
    pub created_at: String,
    pub updated_at: String,
    /// 冗余字段：主服务按 target（切号目标 / 会话客户端）过滤时不必回查请求体。
    pub target: String,
}

impl Job {
    fn new(id: &str, kind: &str, target: &str) -> Self {
        let now = logging::now_iso();
        Self {
            id: id.to_string(),
            kind: kind.to_string(),
            status: status::QUEUED,
            progress: 0,
            total: 100,
            message: String::new(),
            result: json!({}),
            error: None,
            created_at: now.clone(),
            updated_at: now,
            target: target.to_string(),
        }
    }

    fn finished(&self) -> bool {
        matches!(self.status, status::DONE | status::ERROR)
    }
}

#[derive(Default)]
struct StoreInner {
    jobs: BTreeMap<String, Job>,
    order: VecDeque<String>,
}

/// 任务存储（克隆共享同一份数据）。
#[derive(Clone, Default)]
pub struct JobStore {
    inner: Arc<Mutex<StoreInner>>,
}

impl JobStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn insert(&self, job: Job) {
        let Ok(mut inner) = self.inner.lock() else {
            return;
        };
        inner.order.push_back(job.id.clone());
        inner.jobs.insert(job.id.clone(), job);
        Self::prune(&mut inner);
    }

    /// 淘汰最老的已结束任务，直到回到上限内。
    fn prune(inner: &mut StoreInner) {
        while inner.jobs.len() > MAX_JOBS {
            let Some(position) = inner
                .order
                .iter()
                .position(|id| inner.jobs.get(id).is_some_and(Job::finished))
            else {
                return;
            };
            if let Some(id) = inner.order.remove(position) {
                inner.jobs.remove(&id);
            }
        }
    }

    pub fn get(&self, job_id: &str) -> Option<Job> {
        self.inner
            .lock()
            .ok()
            .and_then(|inner| inner.jobs.get(job_id).cloned())
    }

    /// 更新任务；任务不存在时静默忽略（已被淘汰）。
    pub fn update(&self, job_id: &str, change: impl FnOnce(&mut Job)) {
        let Ok(mut inner) = self.inner.lock() else {
            return;
        };
        if let Some(job) = inner.jobs.get_mut(job_id) {
            change(job);
            job.updated_at = logging::now_iso();
        }
    }

    /// 当前保留的任务数（测试用）。
    pub fn len(&self) -> usize {
        self.inner.lock().map(|inner| inner.jobs.len()).unwrap_or(0)
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// 客户端数据变更闸门（切号与会话复制共用）。
#[derive(Default)]
pub struct SwitchGuard {
    active: AtomicBool,
    current: Mutex<Option<String>>,
}

impl SwitchGuard {
    /// 尝试占用；已被占用返回 `false`。
    pub fn try_acquire(&self, job_id: &str) -> bool {
        if self
            .active
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return false;
        }
        if let Ok(mut current) = self.current.lock() {
            *current = Some(job_id.to_string());
        }
        true
    }

    /// 释放；只释放自己占用的那一个（避免误放后续任务的闸门）。
    pub fn release(&self, job_id: &str) {
        let Ok(mut current) = self.current.lock() else {
            return;
        };
        if current.as_deref() == Some(job_id) {
            *current = None;
            self.active.store(false, Ordering::Release);
        }
    }

    /// 当前占用者（冲突响应里的 `details.jobId`）。
    pub fn current(&self) -> Option<String> {
        self.current.lock().ok().and_then(|guard| guard.clone())
    }
}

/// 同步接口持有的闸门句柄（离开作用域即释放）。
pub struct ClientOpLock {
    guard: Arc<SwitchGuard>,
    lock_id: String,
}

impl Drop for ClientOpLock {
    fn drop(&mut self) {
        self.guard.release(&self.lock_id);
    }
}

/// 闸门的 RAII 释放器：任务正常结束、提前返回或 panic 都会释放。
struct GuardRelease {
    guard: Arc<SwitchGuard>,
    job_id: String,
}

impl Drop for GuardRelease {
    fn drop(&mut self) {
        self.guard.release(&self.job_id);
    }
}

/// 任务编排器。
pub struct JobRuntime {
    jobs: JobStore,
    guard: Arc<SwitchGuard>,
    runner: Arc<dyn SwitchRunner>,
    copy_runner: Arc<dyn CopyRunner>,
}

impl JobRuntime {
    pub fn new(runner: Arc<dyn SwitchRunner>) -> Self {
        Self::with_runners(runner, Arc::new(RealCopyRunner))
    }

    /// 自定义执行器组合（测试注入假实现）。
    pub fn with_runners(runner: Arc<dyn SwitchRunner>, copy_runner: Arc<dyn CopyRunner>) -> Self {
        Self {
            jobs: JobStore::new(),
            guard: Arc::new(SwitchGuard::default()),
            runner,
            copy_runner,
        }
    }

    pub fn job(&self, job_id: &str) -> Option<Job> {
        self.jobs.get(job_id)
    }

    /// 任务存储句柄（测试用）。
    pub fn jobs(&self) -> &JobStore {
        &self.jobs
    }

    /// 当前是否有客户端变更任务在跑（切号或会话复制）。
    pub fn switch_in_progress(&self) -> Option<String> {
        self.guard.current()
    }

    /// 创建并启动一个切换任务；冲突返回 409。
    pub fn start_switch(&self, input: SwitchInput) -> Result<Job, ApiError> {
        let target = input.target.as_str().to_string();
        let account_id = input.account.id.clone();
        let secrets = input.account.secrets();
        let runner = self.runner.clone();
        let job_id = format!("job_{}", uuid::Uuid::new_v4().simple());
        if !self.guard.try_acquire(&job_id) {
            return Err(ApiError::switch_in_progress(self.guard.current()));
        }

        let job = Job::new(&job_id, JOB_KIND_SWITCH, &target);
        self.jobs.insert(job.clone());
        let jobs = self.jobs.clone();
        let release = GuardRelease {
            guard: self.guard.clone(),
            job_id: job_id.clone(),
        };
        tokio::spawn(async move {
            let _release = release;
            let label = format!("target={} account={}", target, account_id);
            let work = move |progress: &dyn Fn(u32, &str)| runner.run(&input, progress);
            run_job(jobs, job_id, label, secrets, Box::new(work)).await;
        });

        Ok(job)
    }

    /// 借出「客户端变更」闸门给同步这类同步接口使用（RAII 释放）。
    ///
    /// 冲突码由调用方指定（切号 / 复制 / 同步各有自己的码），HTTP 状态统一 409。
    pub fn try_client_lock(&self, code: &'static str) -> Result<ClientOpLock, ApiError> {
        let lock_id = format!("lock_{}", uuid::Uuid::new_v4().simple());
        if !self.guard.try_acquire(&lock_id) {
            return Err(ApiError::client_busy(code, self.guard.current()));
        }
        Ok(ClientOpLock {
            guard: self.guard.clone(),
            lock_id,
        })
    }

    /// 创建并启动一个会话复制任务；与切号共用闸门，冲突 409 `session_copy_in_progress`。
    pub fn start_session_copy(&self, request: CopyRequest) -> Result<Job, ApiError> {
        request.validate().map_err(|error| {
            if error.code == code::NOT_SUPPORTED {
                ApiError::not_supported(error.message)
            } else {
                ApiError::invalid_request(error.message)
            }
        })?;
        let job_id = format!("job_{}", uuid::Uuid::new_v4().simple());
        if !self.guard.try_acquire(&job_id) {
            return Err(ApiError::copy_in_progress(self.guard.current()));
        }

        let target = request.client.as_str().to_string();
        let label = format!(
            "client={} {}→{} sessions={}",
            target,
            request.from.id,
            request.to.id,
            request.session_ids.len()
        );
        let job = Job::new(&job_id, sessions::JOB_KIND_COPY, &target);
        self.jobs.insert(job.clone());

        let copy_runner = self.copy_runner.clone();
        let jobs = self.jobs.clone();
        let release = GuardRelease {
            guard: self.guard.clone(),
            job_id: job_id.clone(),
        };
        tokio::spawn(async move {
            let _release = release;
            let work = move |progress: &dyn Fn(u32, &str)| copy_runner.run(&request, progress);
            // 会话复制不需要任何凭据：`secrets` 传空。
            run_job(jobs, job_id, label, Vec::new(), Box::new(work)).await;
        });

        Ok(job)
    }
}

/// 任务执行体：进度回写 + 状态收尾 + 凭据登记/释放。
async fn run_job(
    jobs: JobStore,
    job_id: String,
    label: String,
    secrets: Vec<String>,
    work: Box<dyn FnOnce(&dyn Fn(u32, &str)) -> Result<Value, RunError> + Send>,
) {
    jobs.update(&job_id, |job| {
        job.status = status::RUNNING;
        job.message = "已开始".to_string();
    });
    logging::info(&format!("job {job_id} 开始：{label}"));

    // 凭据登记只在执行期间生效：任务收尾时由 `SecretsGuard` 按引用计数释放。
    logging::register_secrets(secrets.clone());
    let _secrets_guard = SecretsGuard(secrets);

    let jobs_for_progress = jobs.clone();
    let id_for_progress = job_id.clone();
    let progress = move |percent: u32, message: &str| {
        let percent = percent.min(100);
        let message = logging::redact(message);
        logging::info(&format!("job {id_for_progress} {percent}% {message}"));
        jobs_for_progress.update(&id_for_progress, |job| {
            job.progress = percent;
            job.message = message;
        });
    };

    let joined = tokio::task::spawn_blocking(move || work(&progress)).await;

    match joined {
        Ok(Ok(value)) => {
            let value = logging::redact_json(&value);
            let summary = value
                .get("copiedCount")
                .and_then(Value::as_u64)
                .map(|count| format!("复制 {count} 个会话"))
                .unwrap_or_else(|| "切换完成".to_string());
            jobs.update(&job_id, |job| {
                job.status = status::DONE;
                job.progress = 100;
                job.message = summary;
                job.result = value;
                job.error = None;
            });
            logging::info(&format!("job {job_id} 完成"));
        }
        Ok(Err(error)) => {
            let message = logging::redact(&error.message);
            let error = error_to_json(error);
            jobs.update(&job_id, |job| {
                job.status = status::ERROR;
                job.message = message.clone();
                job.error = Some(error);
            });
            logging::error(&format!("job {job_id} 失败：{message}"));
        }
        Err(join_error) => {
            let error = error_to_json(RunError::internal(format!(
                "任务执行异常终止：{join_error}"
            )));
            jobs.update(&job_id, |job| {
                job.status = status::ERROR;
                job.message = "任务执行异常终止".to_string();
                job.error = Some(error);
            });
            logging::error(&format!("job {job_id} 异常终止：{join_error}"));
        }
    }
}

/// 凭据登记的作用域守卫：正常结束或 panic 展开都会释放引用计数。
struct SecretsGuard(Vec<String>);

impl Drop for SecretsGuard {
    fn drop(&mut self) {
        logging::release_secrets(&self.0);
    }
}

fn error_to_json(error: RunError) -> Value {
    json!({
        "code": error.code,
        "message": logging::redact(&error.message),
        "details": logging::redact_json(&error.details),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn job_store_prunes_finished_jobs_beyond_limit() {
        let store = JobStore::new();
        let mut jobs = Vec::new();
        for index in 0..(MAX_JOBS + 5) {
            let id = format!("job_{index}");
            let mut job = Job::new(&id, JOB_KIND_SWITCH, "workbuddy");
            job.status = status::DONE;
            store.insert(job);
            jobs.push(id);
        }
        assert!(store.len() <= MAX_JOBS, "{}", store.len());
        assert!(store.get("job_0").is_none(), "最老的已完成任务应被淘汰");
        assert!(store.get(&jobs[jobs.len() - 1]).is_some());
    }

    #[test]
    fn guard_allows_only_one_owner_and_releases_by_id() {
        let guard = SwitchGuard::default();
        assert!(guard.try_acquire("job_a"));
        assert!(!guard.try_acquire("job_b"));
        assert_eq!(guard.current().as_deref(), Some("job_a"));
        // 非持有者不能释放。
        guard.release("job_b");
        assert_eq!(guard.current().as_deref(), Some("job_a"));
        guard.release("job_a");
        assert_eq!(guard.current(), None);
        assert!(guard.try_acquire("job_b"));
    }

    #[test]
    fn job_serialization_uses_contract_field_names() {
        let job = Job::new("job_1", JOB_KIND_SWITCH, "workbuddy");
        let value = serde_json::to_value(&job).unwrap();
        assert_eq!(value["type"], "switch.run");
        assert_eq!(value["status"], "queued");
        assert_eq!(value["progress"], 0);
        assert!(value["error"].is_null());
        assert!(value.get("createdAt").is_some());
        assert!(value.get("target").is_some());

        let copy = Job::new("job_2", sessions::JOB_KIND_COPY, "ide");
        assert_eq!(
            serde_json::to_value(&copy).unwrap()["type"],
            "session.copy"
        );
    }
}
