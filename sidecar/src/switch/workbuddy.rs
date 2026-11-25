//! WorkBuddy 桌面端切号（Windows 首选路径，macOS / Linux 由 core 分支覆盖）。
//!
//! 顺序固定：**关进程 → 写登录态文件 → 启动**（`wb-switch-core` 的 design §1）。
//! 与上游 `switch::switch_account` 的差别：
//!
//! - 不读 `~/.wb-switch/accounts.json`：账号对象由主服务解密后经请求体传入，在内存里
//!   构造成 core 认的记录形状，直接喂给 `auth_file::write_account_to_auth_file`。
//! - 不做会话复制/同步（下一里程碑），因此也不需要 core 的档位操作锁。
//! - 不写 `~/.wb-switch/backups`：备份由主服务自己持有（账号库是唯一真源）。

use std::path::Path;

use serde_json::{json, Value};

use wb_switch_core::modules::auth_file;
use wb_switch_core::modules::process;

use crate::model::SwitchInput;
use crate::switch::RunError;

/// 关闭 WorkBuddy 的等待上限（秒）：与上游 `switch_account` 的 20s 一致。
const CLOSE_TIMEOUT_SECS: i64 = 20;

/// 执行 WorkBuddy 切号。
pub fn run(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    let variant = input.account.variant();
    let restart = input.options.restart_enabled();
    let account = input.account.to_core_account();
    let uid_masked = input.account.uid_masked();
    let nickname = input.account.nickname.clone().unwrap_or_default();

    let mut client_closed = false;
    if restart {
        progress(10, "正在关闭 WorkBuddy…");
        // 未运行时 core 的 close_workbuddy 直接返回 Ok（不产生副作用）。
        process::close_workbuddy(variant, CLOSE_TIMEOUT_SECS).map_err(|error| {
            RunError::process_error(format!("关闭 WorkBuddy 失败：{error}"))
                .with_details(json!({ "stage": "close", "variant": variant.as_str() }))
        })?;
        client_closed = true;
    }

    progress(50, "正在写入登录态文件…");
    let auth_file = auth_file::auth_file_path(variant);
    // 写前还原点只留在内存（不写文件、不碰 `~/.wb-switch/backups`）。
    let previous_text = std::fs::read_to_string(&auth_file).ok();
    if let Err(error) = auth_file::write_account_to_auth_file(&account, variant) {
        restore_auth_file(&auth_file, previous_text.as_deref());
        return Err(
            RunError::io_error(format!("写入 WorkBuddy 登录态失败：{error}")).with_details(json!({
                "stage": "write_auth_file",
                "authFile": path_text(&auth_file),
            })),
        );
    }

    let mut launched = false;
    if restart {
        progress(80, "正在启动 WorkBuddy…");
        let app = auth_file::workbuddy_app_path(variant);
        let progress_sink = |message: &str| progress(85, message);
        let sink: &dyn Fn(&str) = &progress_sink;
        process::launch_workbuddy(variant, Some(sink)).map_err(|error| {
            // 登录态已经写成功：错误里必须说清楚，否则主服务会以为什么都没发生。
            let code = if error.contains("未找到 WorkBuddy 程序") {
                crate::error::code::CLIENT_NOT_INSTALLED
            } else {
                crate::error::code::PROCESS_ERROR
            };
            RunError::new(code, format!("启动 WorkBuddy 失败：{error}")).with_details(json!({
                "stage": "launch",
                "authWritten": true,
                "authFile": path_text(&auth_file),
                "appPath": path_text(&app),
            }))
        })?;
        launched = true;
    }

    progress(100, "WorkBuddy 登录态已更新");

    Ok(json!({
        "ok": true,
        "target": "workbuddy",
        "variant": variant.as_str(),
        "uidMasked": uid_masked,
        "nickname": nickname,
        "authFile": path_text(&auth_file),
        "restart": restart,
        "clientClosed": client_closed,
        "launched": launched,
        // 写入前的既有登录态只留在内存做还原点（不落盘）。
        "backup": { "kind": "in-memory", "previousPresent": previous_text.is_some() },
        "restartRequired": !restart,
    }))
}

/// best-effort 回滚：写失败时把登录态恢复到写入前（原来没有文件就删掉半成品）。
fn restore_auth_file(path: &Path, previous: Option<&str>) {
    match previous {
        Some(content) => {
            let _ = wb_switch_core::modules::config::atomic_write(path, content);
        }
        None => {
            let _ = std::fs::remove_file(path);
        }
    }
}

fn path_text(path: &Path) -> String {
    path.to_string_lossy().to_string()
}
