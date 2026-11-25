//! 客户端进程控制：运行探测 / 优雅关闭 / 重开，抽象成可注入的 [`ClientControl`]。
//!
//! 为什么要有这层：切号流程里「先校验 → 运行中则关 → 写 → 重开」的顺序是安全关键，
//! 而真实关闭/启动会动用户的编辑器。把进程侧收敛到一个 trait 后，
//! - 生产实现直接转发 core 的公开 API（VS Code / CodeBuddy IDE）或本 crate 的
//!   Win32 助手（JetBrains，core 未公开其进程 API）；
//! - 测试注入假实现，就能在**不碰任何进程**的前提下覆盖「运行中 + restart=false 报错」
//!   「运行中 + restart=true 先关后写再开」「关闭失败不写入」这三条路径。

use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

use wb_switch_core::modules::vscode_cn_inject::CodeBuddyIdeFlavor;
use wb_switch_core::modules::{codebuddy_cn_ide, codebuddy_ide, vscode_ext};

use crate::win;

/// 关闭 IDE 的等待上限（秒）：与上游 `CLOSE_TIMEOUT_SECS` 一致。
pub const CLOSE_TIMEOUT_SECS: i64 = 60;

/// `prepare` 的结果。
#[derive(Debug, Clone, Copy)]
pub struct PrepareOutcome {
    /// 调用前是否在运行。
    pub was_running: bool,
    /// 是否由本次调用优雅关闭。
    pub closed: bool,
}

/// `prepare` 的失败。
#[derive(Debug, Clone)]
pub enum PrepareError {
    /// 运行中且本次不允许重启（`options.restart=false`）。
    Running,
    /// 关闭失败或超时（不写文件、不强杀）。
    Close(String),
}

/// 客户端进程控制。
pub trait ClientControl: Send + Sync {
    /// 当前是否在运行（探测用，只读）。
    fn is_running(&self) -> bool;

    /// 关闭决策 + 执行：未运行 → `Ok(was_running=false)`；运行中且 `restart=false` →
    /// [`PrepareError::Running`]（不触碰客户端）；运行中且 `restart=true` → 优雅关闭。
    fn prepare(&self, restart: bool) -> Result<PrepareOutcome, PrepareError>;

    /// best-effort 重开「本次由我们关掉」的客户端；本来没关就什么都不做。
    fn relaunch(&self) -> Result<(), String>;
}

// ---------------------------------------------------------------------------
// CodeBuddy IDE（CN / 国际版两条档位共用一套流程）
// ---------------------------------------------------------------------------

/// CodeBuddy 桌面 IDE 的进程控制（转发 core 的公开 API）。
pub struct IdeControl {
    flavor: CodeBuddyIdeFlavor,
}

impl IdeControl {
    pub fn new(flavor: CodeBuddyIdeFlavor) -> Self {
        Self { flavor }
    }
}

impl ClientControl for IdeControl {
    fn is_running(&self) -> bool {
        match self.flavor {
            CodeBuddyIdeFlavor::Cn => codebuddy_cn_ide::is_codebuddy_cn_running(),
            CodeBuddyIdeFlavor::Intl => codebuddy_ide::is_codebuddy_ide_running(),
        }
    }

    fn prepare(&self, restart: bool) -> Result<PrepareOutcome, PrepareError> {
        if !self.is_running() {
            return Ok(PrepareOutcome {
                was_running: false,
                closed: false,
            });
        }
        if !restart {
            return Err(PrepareError::Running);
        }
        let closed = match self.flavor {
            CodeBuddyIdeFlavor::Cn => codebuddy_cn_ide::close_codebuddy_cn(CLOSE_TIMEOUT_SECS),
            CodeBuddyIdeFlavor::Intl => codebuddy_ide::close_codebuddy_ide(CLOSE_TIMEOUT_SECS),
        };
        closed.map_err(PrepareError::Close)?;
        Ok(PrepareOutcome {
            was_running: true,
            closed: true,
        })
    }

    fn relaunch(&self) -> Result<(), String> {
        match self.flavor {
            CodeBuddyIdeFlavor::Cn => codebuddy_cn_ide::launch_codebuddy_cn(),
            CodeBuddyIdeFlavor::Intl => codebuddy_ide::launch_codebuddy_ide(),
        }
    }
}

// ---------------------------------------------------------------------------
// VS Code：关闭前必须采集窗口快照（core 的 ClosedEditor），重开要用
// ---------------------------------------------------------------------------

/// VS Code 的进程控制。
#[derive(Default)]
pub struct VscodeControl {
    closed: Mutex<Option<vscode_ext::ClosedEditor>>,
}

impl VscodeControl {
    pub fn new() -> Self {
        Self::default()
    }
}

impl ClientControl for VscodeControl {
    fn is_running(&self) -> bool {
        vscode_ext::is_vscode_running()
    }

    fn prepare(&self, restart: bool) -> Result<PrepareOutcome, PrepareError> {
        if !self.is_running() {
            return Ok(PrepareOutcome {
                was_running: false,
                closed: false,
            });
        }
        if !restart {
            return Err(PrepareError::Running);
        }
        // core 负责「优雅退出 + 等待进程消失」，超时只报错、绝不强杀。
        match vscode_ext::close_vscode_for_switch(true) {
            Ok(Some(closed)) => {
                if let Ok(mut slot) = self.closed.lock() {
                    *slot = Some(closed);
                }
                Ok(PrepareOutcome {
                    was_running: true,
                    closed: true,
                })
            }
            Ok(None) => Ok(PrepareOutcome {
                was_running: true,
                closed: false,
            }),
            Err(error) => Err(PrepareError::Close(error)),
        }
    }

    fn relaunch(&self) -> Result<(), String> {
        let closed = self.closed.lock().ok().and_then(|mut slot| slot.take());
        match closed {
            Some(closed) => vscode_ext::relaunch_closed_editor(&closed),
            None => Ok(()),
        }
    }
}

// ---------------------------------------------------------------------------
// JetBrains：core 未公开进程 API，这里按同一语义自实现（不读账号库）
// ---------------------------------------------------------------------------

/// 受支持产品的 Windows 主进程映像名（`<product>64.exe`，zip / exe 安装通用）。
pub const JETBRAINS_IMAGE_NAMES: [&str; 4] = [
    "idea64.exe",
    "pycharm64.exe",
    "idea.exe",
    "pycharm.exe",
];

/// 运行中的 JetBrains IDE 实例。
#[derive(Debug, Clone)]
pub struct JetbrainsInstance {
    pub pid: u32,
    /// 主进程可执行文件（重开用；取不到就只能报「请手动打开」）。
    pub exe: Option<PathBuf>,
    /// 由安装目录 `product-info.json#dataDirectoryName` 解析出的配置目录名。
    pub config_dir: Option<String>,
}

/// 采集运行中的 JetBrains IDE 快照。
///
/// 映射不到配置目录的进程也会返回（`config_dir=None`），由调用方决定「不动它」并提示用户；
/// 绝不因为映射失败就去关一个不知道属于哪个产品的进程。
pub fn jetbrains_instances() -> Vec<JetbrainsInstance> {
    let images: Vec<&str> = JETBRAINS_IMAGE_NAMES.to_vec();
    let mut rows = Vec::new();
    for (image, pid) in win::running_images(&images) {
        let exe = win::process_exe(pid);
        let config_dir = exe.as_deref().and_then(config_dir_name_from_exe);
        // 配置目录名只从 product-info.json 取：映像名里没有版本号，猜不出来。
        let _ = image;
        rows.push(JetbrainsInstance {
            pid,
            exe,
            config_dir,
        });
    }
    rows
}

/// 从主进程 exe 反推配置目录名：`<root>/bin/<x>.exe` → `<root>/product-info.json`。
fn config_dir_name_from_exe(exe: &Path) -> Option<String> {
    let install_root = exe.parent()?.parent()?;
    let info = std::fs::read_to_string(install_root.join("product-info.json")).ok()?;
    let value: serde_json::Value = serde_json::from_str(&info).ok()?;
    value
        .get("dataDirectoryName")
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .map(str::to_string)
}

/// JetBrains IDE 的进程控制。
#[derive(Default)]
pub struct JetbrainsControl {
    closed: Mutex<Vec<JetbrainsInstance>>,
}

impl JetbrainsControl {
    pub fn new() -> Self {
        Self::default()
    }
}

impl ClientControl for JetbrainsControl {
    fn is_running(&self) -> bool {
        !jetbrains_instances().is_empty()
    }

    fn prepare(&self, restart: bool) -> Result<PrepareOutcome, PrepareError> {
        let instances = jetbrains_instances();
        if instances.is_empty() {
            return Ok(PrepareOutcome {
                was_running: false,
                closed: false,
            });
        }
        if !restart {
            return Err(PrepareError::Running);
        }
        // 只关「能映射到配置目录」的实例：不知道是哪个产品就绝不碰它。
        let managed: Vec<&JetbrainsInstance> = instances
            .iter()
            .filter(|inst| inst.config_dir.is_some())
            .collect();
        let pids: Vec<u32> = managed.iter().map(|inst| inst.pid).collect();
        if pids.is_empty() {
            return Ok(PrepareOutcome {
                was_running: true,
                closed: false,
            });
        }
        let survivors = win::close_gracefully(
            &pids,
            Duration::from_secs(CLOSE_TIMEOUT_SECS.max(1) as u64),
        );
        if !survivors.is_empty() {
            let list = survivors
                .iter()
                .map(u32::to_string)
                .collect::<Vec<_>>()
                .join(", ");
            return Err(PrepareError::Close(format!(
                "等待 JetBrains IDE 退出超时（仍有进程运行: {list}）。请处理 IDE 内的保存提示后重试"
            )));
        }
        if let Ok(mut slot) = self.closed.lock() {
            *slot = managed.into_iter().cloned().collect();
        }
        Ok(PrepareOutcome {
            was_running: true,
            closed: true,
        })
    }

    fn relaunch(&self) -> Result<(), String> {
        let closed = self
            .closed
            .lock()
            .map(|mut slot| std::mem::take(&mut *slot))
            .unwrap_or_default();
        let mut errors = Vec::new();
        for instance in closed {
            let Some(exe) = instance.exe else {
                errors.push(format!("进程 {} 缺少可执行文件路径", instance.pid));
                continue;
            };
            if let Err(error) = spawn_detached(&exe) {
                errors.push(format!("{}: {error}", exe.display()));
            }
        }
        if errors.is_empty() {
            Ok(())
        } else {
            Err(format!(
                "已写入凭证，但自动重新打开 IDE 失败：{}",
                errors.join("；")
            ))
        }
    }
}

fn spawn_detached(exe: &Path) -> Result<(), String> {
    use std::process::{Command, Stdio};
    let mut command = Command::new(exe);
    command.stdout(Stdio::null()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        command.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }
    command
        .spawn()
        .map(|_| ())
        .map_err(|error| error.to_string())
}
