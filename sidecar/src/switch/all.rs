//! `target=all`：按固定顺序扇出到五端，**任一端失败继续其余**，最后聚合每端结果。
//!
//! 顺序：`workbuddy → ide → cli → vscode → jetbrains`（与主服务展示顺序一致）。
//!
//! 语义边界：
//! - **不做跨端回滚**：已成功的端保持成功，失败端自行回滚（各 target 内部已把写入前的
//!   值留在内存里，写失败就还原自己那一份）；
//! - 任务本身仍算「完成」（`status=done`）：每端的成败在 `results[]` 里，
//!   `ok` 只有在五端全部 `done` 时才为 `true`；
//! - 进度按端等分（每端占 20%），子步骤进度映射进各自的区间。

use serde_json::{json, Value};

use crate::logging;
use crate::model::{SwitchInput, Target};
use crate::switch::{cli, ide, jetbrains, vscode, workbuddy, RunError};

// 扇出顺序的唯一来源是 `Target::All::sub_targets()`（见 `model.rs`），这里不再重复定义。

/// 各端依赖（测试用临时目录 + 假进程控制替代）。
pub struct Deps {
    pub ide: ide::Deps,
    pub vscode: vscode::Deps,
    pub jetbrains: jetbrains::Deps,
}

impl Deps {
    /// 生产依赖：IDE 档位跟随账号档位（cn → CN IDE，ai → 国际版 IDE）。
    pub fn production(
        variant: wb_switch_core::modules::variant::WbVariant,
    ) -> Self {
        Self {
            ide: ide::Deps::production(ide::flavor_for_variant(variant)),
            vscode: vscode::Deps::production(),
            jetbrains: jetbrains::Deps::production(),
        }
    }
}

/// 生产入口。
pub fn run(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    let deps = Deps::production(input.account.variant());
    run_with(input, progress, &deps)
}

/// 可注入依赖的入口。
pub fn run_with(
    input: &SwitchInput,
    progress: &dyn Fn(u32, &str),
    deps: &Deps,
) -> Result<Value, RunError> {
    let order = Target::All.sub_targets();
    let total = order.len() as u32;
    let mut results: Vec<Value> = Vec::new();

    for (index, target) in order.iter().enumerate() {
        let base = index as u32 * 100 / total;
        let slice = 100 / total;
        let sub_progress = |percent: u32, message: &str| {
            let mapped = base + (percent.min(100) * slice) / 100;
            progress(mapped, message);
        };

        if !target.implemented() {
            results.push(json!({
                "target": target.as_str(),
                "status": "skipped",
                "error": {
                    "code": crate::error::code::NOT_SUPPORTED,
                    "message": format!("target={} 在当前平台未实现，已跳过", target.as_str()),
                    "details": {},
                },
                "restartRequired": false,
            }));
            continue;
        }

        match run_one(*target, input, &sub_progress, deps) {
            Ok(value) => {
                let restart_required = value
                    .get("restartRequired")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                logging::info(&format!("all: {} 完成", target.as_str()));
                results.push(json!({
                    "target": target.as_str(),
                    "status": "done",
                    "restartRequired": restart_required,
                    "result": value,
                }));
            }
            Err(error) => {
                logging::warn(&format!(
                    "all: {} 失败（继续其余端）：{}",
                    target.as_str(),
                    error.code
                ));
                results.push(json!({
                    "target": target.as_str(),
                    "status": "error",
                    "error": {
                        "code": error.code,
                        "message": logging::redact(&error.message),
                        "details": logging::redact_json(&error.details),
                    },
                    "restartRequired": false,
                }));
            }
        }
    }

    progress(100, "五端处理完毕");
    let ok = results
        .iter()
        .all(|entry| entry["status"].as_str() == Some("done"));
    let restart_required = results
        .iter()
        .any(|entry| entry["restartRequired"].as_bool().unwrap_or(false));
    let done = results
        .iter()
        .filter(|entry| entry["status"].as_str() == Some("done"))
        .count();

    Ok(json!({
        "ok": ok,
        "target": "all",
        "doneCount": done,
        "totalCount": order.len(),
        "results": results,
        "restartRequired": restart_required,
    }))
}

fn run_one(
    target: Target,
    input: &SwitchInput,
    progress: &dyn Fn(u32, &str),
    deps: &Deps,
) -> Result<Value, RunError> {
    match target {
        Target::Workbuddy => workbuddy::run(input, progress),
        Target::Ide => ide::run_with(input, progress, &deps.ide),
        Target::Cli => cli::run(input, progress),
        Target::Vscode => vscode::run_with(input, progress, &deps.vscode),
        Target::Jetbrains => jetbrains::run_with(input, progress, &deps.jetbrains),
        Target::All => Err(RunError::internal("target=all 不能递归扇出")),
    }
}
