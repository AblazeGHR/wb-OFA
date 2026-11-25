//! 集成测试共用夹具：临时目录、假进程控制、Chromium Local State 生成。
//!
//! `tests/support/` 不是测试目标（只有 `tests/*.rs` 才是），由各测试文件 `mod support;` 引入。

#![allow(dead_code)]

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use serde_json::{json, Value};

use ofa_sidecar::model::{SwitchInput, SwitchOptions, Target};
use ofa_sidecar::switch::client::{ClientControl, PrepareError, PrepareOutcome};

/// 自清理临时目录。
pub struct TempDir {
    path: PathBuf,
}

impl TempDir {
    pub fn new(tag: &str) -> Self {
        let path = std::env::temp_dir().join(format!(
            "ofa-sidecar-{tag}-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir_all(&path).expect("创建临时目录");
        Self { path }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn join(&self, segments: &[&str]) -> PathBuf {
        let mut path = self.path.clone();
        for segment in segments {
            path = path.join(segment);
        }
        path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

/// 假进程控制：只在内存里记账，绝不动真实进程。
pub struct FakeControl {
    running: bool,
    close_error: Option<String>,
    relaunch_error: Option<String>,
    pub closed_count: Arc<AtomicUsize>,
    pub relaunch_count: Arc<AtomicUsize>,
    pub prepare_calls: Arc<AtomicUsize>,
}

impl FakeControl {
    /// 客户端未运行。
    pub fn idle() -> Self {
        Self {
            running: false,
            close_error: None,
            relaunch_error: None,
            closed_count: Arc::new(AtomicUsize::new(0)),
            relaunch_count: Arc::new(AtomicUsize::new(0)),
            prepare_calls: Arc::new(AtomicUsize::new(0)),
        }
    }

    /// 客户端正在运行。
    pub fn running() -> Self {
        Self {
            running: true,
            ..Self::idle()
        }
    }

    /// 关闭会失败（模拟超时 / 用户取消）。
    pub fn failing_close(message: &str) -> Self {
        Self {
            running: true,
            close_error: Some(message.to_string()),
            ..Self::idle()
        }
    }

    /// 重开会失败。
    pub fn failing_relaunch(message: &str) -> Self {
        Self {
            running: true,
            relaunch_error: Some(message.to_string()),
            ..Self::idle()
        }
    }

    pub fn closed(&self) -> usize {
        self.closed_count.load(Ordering::SeqCst)
    }

    pub fn relaunched(&self) -> usize {
        self.relaunch_count.load(Ordering::SeqCst)
    }
}

impl ClientControl for FakeControl {
    fn is_running(&self) -> bool {
        self.running
    }

    fn prepare(&self, restart: bool) -> Result<PrepareOutcome, PrepareError> {
        self.prepare_calls.fetch_add(1, Ordering::SeqCst);
        if !self.running {
            return Ok(PrepareOutcome {
                was_running: false,
                closed: false,
            });
        }
        if !restart {
            return Err(PrepareError::Running);
        }
        if let Some(error) = &self.close_error {
            return Err(PrepareError::Close(error.clone()));
        }
        self.closed_count.fetch_add(1, Ordering::SeqCst);
        Ok(PrepareOutcome {
            was_running: true,
            closed: true,
        })
    }

    fn relaunch(&self) -> Result<(), String> {
        if let Some(error) = &self.relaunch_error {
            return Err(error.clone());
        }
        self.relaunch_count.fetch_add(1, Ordering::SeqCst);
        Ok(())
    }
}

/// 构造一个"假账号"请求。
pub fn make_input(target: Target, variant: &str, token: &str, restart: bool) -> SwitchInput {
    let request: ofa_sidecar::SwitchRequest = serde_json::from_value(json!({
        "target": target.as_str(),
        "account": {
            "id": "acc_test",
            "variant": variant,
            "nickname": "测试账号",
            "accessToken": token,
            "refreshToken": "refresh-token-for-tests",
            "expiresAt": 1_800_000_000_000_i64,
            "raw": {
                "account": {"uid": "uid-abcdef1234", "nickname": "测试账号"},
                "auth": {
                    "accessToken": token,
                    "domain": if variant == "ai" { "www.workbuddy.ai" } else { "www.codebuddy.cn" },
                    "tokenType": "Bearer"
                }
            }
        },
        "options": {"restart": restart}
    }))
    .expect("请求体应能解析");
    let mut input = SwitchInput::from_request(request).expect("请求应校验通过");
    input.options = SwitchOptions {
        restart: Some(restart),
    };
    input
}

// ---------------------------------------------------------------------------
// Chromium Safe Storage 夹具
// ---------------------------------------------------------------------------

/// 在指定目录生成 `Local State`（`os_crypt.encrypted_key` = "DPAPI" + DPAPI(key) 的 base64）。
///
/// 这是让 `inject_secret_for` 在沙箱目录里真正走通「DPAPI → AES-256-GCM v10」的前提；
/// 不生成它时上游会明确报「未找到 Local State」。
#[cfg(windows)]
pub fn write_local_state(data_dir: &Path) {
    use base64::Engine as _;

    // 固定 32 字节 AES-256 密钥就够：测试只关心格式自洽，不关心随机性。
    let key: Vec<u8> = (0u8..32).map(|index| index.wrapping_mul(7).wrapping_add(13)).collect();
    let protected = dpapi_protect(&key).expect("DPAPI 保护应成功");
    let mut blob = b"DPAPI".to_vec();
    blob.extend_from_slice(&protected);
    let encoded = base64::engine::general_purpose::STANDARD.encode(blob);
    let state = json!({ "os_crypt": { "encrypted_key": encoded } });
    std::fs::create_dir_all(data_dir).expect("创建数据目录");
    std::fs::write(
        data_dir.join("Local State"),
        serde_json::to_string(&state).unwrap(),
    )
    .expect("写入 Local State");
}

#[cfg(not(windows))]
pub fn write_local_state(_data_dir: &Path) {}

#[cfg(windows)]
fn dpapi_protect(plaintext: &[u8]) -> Option<Vec<u8>> {
    #[repr(C)]
    struct CryptIntegerBlob {
        cb_data: u32,
        pb_data: *mut u8,
    }

    #[link(name = "crypt32")]
    extern "system" {
        fn CryptProtectData(
            data_in: *mut CryptIntegerBlob,
            description: *const u16,
            entropy: *const CryptIntegerBlob,
            reserved: *mut std::ffi::c_void,
            prompt: *mut std::ffi::c_void,
            flags: u32,
            data_out: *mut CryptIntegerBlob,
        ) -> i32;
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn LocalFree(memory: *mut std::ffi::c_void) -> *mut std::ffi::c_void;
    }

    unsafe {
        let mut input = CryptIntegerBlob {
            cb_data: plaintext.len() as u32,
            pb_data: plaintext.as_ptr() as *mut u8,
        };
        let mut output = CryptIntegerBlob {
            cb_data: 0,
            pb_data: std::ptr::null_mut(),
        };
        let ok = CryptProtectData(
            &mut input,
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            0,
            &mut output,
        );
        if ok == 0 || output.pb_data.is_null() || output.cb_data == 0 {
            return None;
        }
        let bytes = std::slice::from_raw_parts(output.pb_data, output.cb_data as usize).to_vec();
        LocalFree(output.pb_data as *mut std::ffi::c_void);
        Some(bytes)
    }
}

/// 建一个空 state.vscdb（SQLite 会自动初始化；`inject_secret_for` 负责建表）。
pub fn touch_state_db(data_dir: &Path) -> PathBuf {
    let db = data_dir
        .join("User")
        .join("globalStorage")
        .join("state.vscdb");
    std::fs::create_dir_all(db.parent().unwrap()).expect("创建 globalStorage");
    if !db.exists() {
        std::fs::write(&db, b"").expect("创建空 state.vscdb");
    }
    db
}

/// 便捷：读某个 state.vscdb 中 Json 载荷（通过 core 的解密读接口）。
pub fn read_secret_json(
    target: &wb_switch_core::modules::vscode_cn_inject::VscodeSafeStorageTarget,
    data_dir: &Path,
) -> Option<Value> {
    let secret =
        wb_switch_core::modules::vscode_cn_inject::read_secret_for(target, Some(data_dir)).ok()?;
    let secret = secret?;
    serde_json::from_str(&secret).ok()
}
