//! Windows 侧最小系统调用面：进程探测、优雅关闭、可执行文件路径。
//!
//! 与上游 `jetbrains::win_close` 同一思路：只用 `extern "system"` 声明真正需要的几个
//! Win32 函数，不引入 `windows` crate 的 feature 面（依赖图只增不减，收益不抵成本）。
//!
//! 语义约定（与上游一致）：
//! - **绝不强杀**：JetBrains 的 AWT/Swing 主窗口对 `WM_CLOSE` 静默忽略，只认
//!   `WM_SYSCOMMAND/SC_CLOSE`（走 `windowClosing` 链，IDE 自己弹「确认退出」），
//!   因此这里发 SC_CLOSE，并对随后新出现的可见窗口补一个 Enter（默认按钮 = 退出）。
//! - 超时只返回仍存活的 PID，由调用方决定报错文案。
//!
//! 非 Windows 平台提供同名空实现，让上层代码无需到处 `cfg`。

#[cfg(windows)]
pub use imp::{close_gracefully, image_pids, pid_alive, process_exe, running_images};

/// 判断一组映像名里哪些进程在跑（`tasklist` 一次查询，快）。
#[cfg(not(windows))]
pub fn running_images(_images: &[&str]) -> Vec<(String, u32)> {
    Vec::new()
}

/// 优雅关闭一组 PID，返回超时后仍存活的 PID（空 = 全部退出）。
#[cfg(not(windows))]
pub fn close_gracefully(_pids: &[u32], _timeout: std::time::Duration) -> Vec<u32> {
    Vec::new()
}

/// 进程是否仍存活。
#[cfg(not(windows))]
pub fn pid_alive(_pid: u32) -> bool {
    false
}

/// 进程映像文件路径。
#[cfg(not(windows))]
pub fn process_exe(_pid: u32) -> Option<std::path::PathBuf> {
    None
}

/// 一组映像名对应的全部 PID（便捷包装）。
#[cfg(not(windows))]
pub fn image_pids(_images: &[&str]) -> Vec<u32> {
    Vec::new()
}

#[cfg(windows)]
mod imp {
    use std::path::PathBuf;
    use std::time::{Duration, Instant};

    // -----------------------------------------------------------------
    // user32：窗口枚举 + 关闭消息
    // -----------------------------------------------------------------
    #[link(name = "user32")]
    extern "system" {
        fn EnumWindows(callback: WndEnumProc, lparam: isize) -> i32;
        fn GetWindowThreadProcessId(hwnd: isize, process_id: *mut u32) -> u32;
        fn IsWindowVisible(hwnd: isize) -> i32;
        fn PostMessageW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> i32;
        fn SetForegroundWindow(hwnd: isize) -> i32;
    }
    type WndEnumProc = Option<unsafe extern "system" fn(isize, isize) -> i32>;

    const WM_SYSCOMMAND: u32 = 0x0112;
    const SC_CLOSE: usize = 0xF060;
    const WM_KEYDOWN: u32 = 0x0100;
    const WM_KEYUP: u32 = 0x0101;
    const VK_RETURN: usize = 0x000D;

    // -----------------------------------------------------------------
    // kernel32：进程生命周期与映像路径
    // -----------------------------------------------------------------
    #[link(name = "kernel32")]
    extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
        fn GetExitCodeProcess(handle: isize, code: *mut u32) -> i32;
        fn CloseHandle(handle: isize) -> i32;
        fn QueryFullProcessImageNameW(
            handle: isize,
            flags: u32,
            buffer: *mut u16,
            size: *mut u32,
        ) -> i32;
    }

    /// `PROCESS_QUERY_LIMITED_INFORMATION`
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    /// `STILL_ACTIVE`
    const STILL_ACTIVE: u32 = 259;

    struct WindowRow {
        hwnd: isize,
        pid: u32,
    }

    unsafe extern "system" fn enum_cb(hwnd: isize, lparam: isize) -> i32 {
        if IsWindowVisible(hwnd) == 0 {
            return 1;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, &mut pid);
        if pid == 0 {
            return 1;
        }
        let rows = &mut *(lparam as *mut Vec<WindowRow>);
        rows.push(WindowRow { hwnd, pid });
        1
    }

    /// 当前全部可见顶层窗口（hwnd + 归属 PID）。
    fn visible_windows() -> Vec<WindowRow> {
        let mut rows: Vec<WindowRow> = Vec::new();
        unsafe {
            EnumWindows(Some(enum_cb), &mut rows as *mut _ as isize);
        }
        rows
    }

    /// 对目标 PID 的窗口发 `SC_CLOSE`；返回命中的窗口数。
    fn post_sc_close(rows: &[WindowRow], pid: u32) -> usize {
        let mut hit = 0;
        for row in rows.iter().filter(|row| row.pid == pid) {
            unsafe {
                PostMessageW(row.hwnd, WM_SYSCOMMAND, SC_CLOSE, 0);
            }
            hit += 1;
            // 一个实例发一次就够：确认框由 IDE 自己弹，多发会叠加对话框。
            break;
        }
        hit
    }

    /// 向确认对话框发 Enter（默认按钮 = 退出）。
    fn confirm_dialog(hwnd: isize) {
        unsafe {
            SetForegroundWindow(hwnd);
            PostMessageW(hwnd, WM_KEYDOWN, VK_RETURN, 0);
            std::thread::sleep(Duration::from_millis(50));
            PostMessageW(hwnd, WM_KEYUP, VK_RETURN, 0);
        }
    }

    /// 进程是否仍存活。
    pub fn pid_alive(pid: u32) -> bool {
        if pid == 0 {
            return false;
        }
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle == 0 {
                return false;
            }
            let mut code: u32 = 0;
            let ok = GetExitCodeProcess(handle, &mut code);
            CloseHandle(handle);
            ok != 0 && code == STILL_ACTIVE
        }
    }

    /// 进程映像完整路径（`QueryFullProcessImageNameW`）。
    pub fn process_exe(pid: u32) -> Option<PathBuf> {
        if pid == 0 {
            return None;
        }
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle == 0 {
                return None;
            }
            let mut buffer = vec![0u16; 1024];
            let mut size = buffer.len() as u32;
            let ok = QueryFullProcessImageNameW(handle, 0, buffer.as_mut_ptr(), &mut size);
            CloseHandle(handle);
            if ok == 0 || size == 0 {
                return None;
            }
            let path = String::from_utf16_lossy(&buffer[..size as usize]);
            Some(PathBuf::from(path))
        }
    }

    /// 用 `tasklist` 列出指定映像名（忽略大小写、精确匹配）的进程。
    ///
    /// 走一次全量 `tasklist /FO CSV /NH`：比按映像名逐次查询快，且能一次拿到全部目标。
    pub fn running_images(images: &[&str]) -> Vec<(String, u32)> {
        if images.is_empty() {
            return Vec::new();
        }
        let output = crate::win::run_tasklist();
        let Some(stdout) = output else {
            return Vec::new();
        };
        let mut rows = Vec::new();
        for line in stdout.lines() {
            let mut fields = line.split("\",\"");
            let image = fields.next().unwrap_or("").trim_matches('"').trim();
            let pid_text = fields.next().unwrap_or("").trim_matches('"').trim();
            if image.is_empty() {
                continue;
            }
            let matched = images
                .iter()
                .any(|want| want.eq_ignore_ascii_case(image));
            if !matched {
                continue;
            }
            if let Ok(pid) = pid_text.parse::<u32>() {
                rows.push((image.to_string(), pid));
            }
        }
        rows
    }

    /// 一组映像名对应的全部 PID。
    pub fn image_pids(images: &[&str]) -> Vec<u32> {
        running_images(images).into_iter().map(|(_, pid)| pid).collect()
    }

    /// 优雅关闭一组 PID；返回超时后仍存活的 PID。
    ///
    /// 流程与上游一致：记录关闭前的可见窗口 → 逐 PID 发 `SC_CLOSE` → 轮询存活
    /// → 期间对「新出现的同 PID 可见窗口」补 Enter（IDE 的退出确认框）。
    pub fn close_gracefully(pids: &[u32], timeout: Duration) -> Vec<u32> {
        let mut pending: Vec<u32> = pids.iter().copied().filter(|pid| pid_alive(*pid)).collect();
        if pending.is_empty() {
            return Vec::new();
        }
        let before: std::collections::HashSet<isize> =
            visible_windows().into_iter().map(|row| row.hwnd).collect();
        let mut confirmed: std::collections::HashSet<isize> = std::collections::HashSet::new();

        let mut windows = visible_windows();
        for pid in &pending {
            post_sc_close(&windows, *pid);
        }

        let deadline = Instant::now() + timeout;
        loop {
            pending.retain(|pid| pid_alive(*pid));
            if pending.is_empty() {
                return Vec::new();
            }
            if Instant::now() >= deadline {
                return pending;
            }
            std::thread::sleep(Duration::from_millis(500));
            windows = visible_windows();
            for window in &windows {
                if pending.contains(&window.pid)
                    && !before.contains(&window.hwnd)
                    && !confirmed.contains(&window.hwnd)
                {
                    confirmed.insert(window.hwnd);
                    confirm_dialog(window.hwnd);
                }
            }
        }
    }
}

/// 跑一次 `tasklist` 并返回 stdout（Windows）。
#[cfg(windows)]
pub(crate) fn run_tasklist() -> Option<String> {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let mut command = Command::new("tasklist");
    command.args(["/FO", "CSV", "/NH"]);
    command.stdout(Stdio::piped()).stderr(Stdio::null());
    command.creation_flags(CREATE_NO_WINDOW);
    let output = command.output().ok()?;
    if !output.status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&output.stdout).to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn self_process_is_alive_and_has_exe_path() {
        if !cfg!(windows) {
            return;
        }
        let pid = std::process::id();
        assert!(pid_alive(pid), "当前进程必须被判为存活");
        let exe = process_exe(pid).expect("应能读到当前进程映像路径");
        let name = exe
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        assert!(name.ends_with(".exe"), "当前进程映像应是 exe: {name}");
    }

    #[test]
    fn dead_pid_is_not_alive() {
        if !cfg!(windows) {
            return;
        }
        // 不存在的 PID：OpenProcess 会失败。
        assert!(!pid_alive(0));
        assert!(!pid_alive(999_999));
    }

    #[test]
    fn close_gracefully_on_dead_pids_returns_empty() {
        if !cfg!(windows) {
            return;
        }
        let survivors = close_gracefully(&[999_999], std::time::Duration::from_millis(100));
        assert!(survivors.is_empty());
    }

    #[test]
    fn running_images_returns_only_requested_names() {
        if !cfg!(windows) {
            return;
        }
        let rows = running_images(&["explorer.exe", "no-such-image-xyz.exe"]);
        for (image, pid) in &rows {
            assert!(image.eq_ignore_ascii_case("explorer.exe"));
            assert!(*pid > 0);
        }
    }
}
