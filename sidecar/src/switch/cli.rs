//! CodeBuddy CLI 切号（Windows：`~/.codebuddy/settings.json` 的 `env` 认证）。
//!
//! # 为什么不是直接调 `codebuddy_cli::switch_active_account`
//!
//! 上游那个入口是「账号库驱动」的：它先 `account::load_accounts()` 从
//! `~/.wb-switch/accounts.json` 里按 id 找账号，再写 `state.json` 与 settings env。
//! OFA 的架构约束是**不读也不写** `~/.wb-switch/accounts.json`（账号库在
//! `data/ofa.db`，且 sidecar 不持久化），所以这里只复用 core 里**不依赖账号库**的部分，
//! 并按上游同一份格式写 settings。
//!
//! 复用的 core API：
//! - [`wb_switch_core::modules::config`]：`home_dir` / `atomic_write` / `now_ms`；
//! - [`wb_switch_core::modules::codebuddy_cli::has_live_session`]：判断是否还有活着的
//!   CLI 会话（读 `~/.codebuddy/sessions/*.json` 心跳，不碰账号库）。
//!
//! 路径与键名与上游 `codebuddy_cli` 保持一致（它把这些常量设成了私有，无法直接引用）：
//! `~/.codebuddy/settings.json` 的 `env.CODEBUDDY_AUTH_TOKEN` /
//! `env.CODEBUDDY_INTERNET_ENVIRONMENT` / `env.CODEBUDDY_BASE_URL`。
//!
//! # 已知限制（跨档位）
//!
//! 上游切档位时还要重写 `~/.codebuddy/local_storage/entry_<md5(key)>.info` 两份运行时
//! 缓存（否则 CLI 仍打旧站点）。本里程碑不做这件事：当 settings 里已有的档位标记与
//! 目标账号档位不一致时返回 `not_supported`，不写出一份「token 变了但站点没变」的
//! 半成品状态。同档位（绝大多数场景）不受影响。

use std::path::PathBuf;

use serde_json::{json, Value};

use wb_switch_core::modules::codebuddy_cli;
use wb_switch_core::modules::config::{atomic_write, home_dir, now_ms};
use wb_switch_core::modules::variant::WbVariant;

use crate::model::{strip_bearer, SwitchInput};
use crate::switch::RunError;

const SETTINGS_DIR: &str = ".codebuddy";
const SETTINGS_FILE: &str = "settings.json";
const CODEBUDDY_AUTH_TOKEN: &str = "CODEBUDDY_AUTH_TOKEN";
const CODEBUDDY_INTERNET_ENVIRONMENT: &str = "CODEBUDDY_INTERNET_ENVIRONMENT";
const CODEBUDDY_BASE_URL: &str = "CODEBUDDY_BASE_URL";
/// 国内站标记（上游 `CN_INTERNET_ENVIRONMENT`）。
const CN_INTERNET_ENVIRONMENT: &str = "internal";
/// 国际站标记（上游 `AI_INTERNET_ENVIRONMENT`）。
const AI_INTERNET_ENVIRONMENT: &str = "public";
/// 国际版 OpenAI 兼容基址：必须是 `/v2`，写门户根地址会 405。
const AI_CLI_OPENAI_BASE_URL: &str = "https://www.codebuddy.ai/v2";

/// CLI 用户级配置文件路径（探测与切号共用同一处拼接）。
pub(crate) fn settings_path() -> PathBuf {
    home_dir().join(SETTINGS_DIR).join(SETTINGS_FILE)
}

/// 执行 CodeBuddy CLI 切号。
pub fn run(input: &SwitchInput, progress: &dyn Fn(u32, &str)) -> Result<Value, RunError> {
    if !cfg!(windows) {
        return Err(RunError::not_supported(
            "CodeBuddy CLI 切号目前只在 Windows 实现（macOS/Linux 走 apiKeyHelper，未适配）",
        ));
    }

    let variant = input.account.variant();
    let settings = settings_path();
    let config_dir = settings.parent().map(|path| path.to_path_buf());

    progress(15, "正在读取 CodeBuddy CLI 配置…");
    let previous_text = std::fs::read_to_string(&settings).ok();
    let mut value: Value = match &previous_text {
        Some(text) => serde_json::from_str(text).map_err(|_| {
            RunError::client_state_error("CodeBuddy CLI settings.json 不是有效 JSON，已放弃写入")
                .with_details(json!({ "settingsPath": settings.to_string_lossy() }))
        })?,
        None => json!({}),
    };

    // 未安装（连配置目录都没有）时不凭空造一份 CLI 配置。
    if previous_text.is_none() {
        let exists = config_dir.as_ref().is_some_and(|dir| dir.is_dir());
        if !exists {
            return Err(RunError::client_not_installed(
                "未检测到 CodeBuddy CLI 配置目录，请先在命令行运行一次 codebuddy 完成初始化",
            )
            .with_details(json!({ "settingsPath": settings.to_string_lossy() })));
        }
    }
    if !value.is_object() {
        return Err(RunError::client_state_error(
            "CodeBuddy CLI settings.json 顶层不是对象，已放弃写入",
        )
        .with_details(json!({ "settingsPath": settings.to_string_lossy() })));
    }

    let expected_region = match variant {
        WbVariant::Cn => CN_INTERNET_ENVIRONMENT,
        WbVariant::Ai => AI_INTERNET_ENVIRONMENT,
    };
    let current_region = value
        .get("env")
        .and_then(Value::as_object)
        .and_then(|env| env.get(CODEBUDDY_INTERNET_ENVIRONMENT))
        .and_then(Value::as_str)
        .map(|text| text.trim().to_ascii_lowercase())
        .filter(|text| !text.is_empty());
    let current_base_url = value
        .get("env")
        .and_then(Value::as_object)
        .and_then(|env| env.get(CODEBUDDY_BASE_URL))
        .and_then(Value::as_str)
        .map(|text| text.trim().to_string())
        .filter(|text| !text.is_empty());

    // 档位一致才动 settings：跨档位还要同步 local_storage 运行时缓存，本里程碑不做。
    let region_known = match &current_region {
        Some(region) => region == expected_region,
        None => current_base_url.is_none(),
    };
    if !region_known {
        return Err(RunError::not_supported(format!(
            "CodeBuddy CLI 当前档位（{}）与目标账号档位（{}）不一致；跨档位切换尚未实现",
            current_region
                .clone()
                .or(current_base_url.clone())
                .unwrap_or_else(|| "未知".to_string()),
            variant.as_str()
        ))
        .with_details(json!({
            "settingsPath": settings.to_string_lossy(),
            "currentRegion": current_region,
            "expectedRegion": expected_region,
        })));
    }

    progress(55, "正在写入 CodeBuddy CLI 认证…");
    let token = strip_bearer(&input.account.access_token);
    {
        let env = value
            .as_object_mut()
            .expect("顶层对象已在上面校验")
            .entry("env")
            .or_insert_with(|| json!({}));
        let Some(env) = env.as_object_mut() else {
            return Err(RunError::client_state_error(
                "CodeBuddy CLI settings.json 的 env 字段不是对象，已放弃写入",
            )
            .with_details(json!({ "settingsPath": settings.to_string_lossy() })));
        };
        env.insert(CODEBUDDY_AUTH_TOKEN.to_string(), json!(token));
        // 档位标记写过一次就固定下来：CLI 启动会把 local_storage 缓存塞进 process.env，
        // 缺省值时可能继续走国内站，明确写出更安全。
        if current_region.is_none() {
            env.insert(
                CODEBUDDY_INTERNET_ENVIRONMENT.to_string(),
                json!(expected_region),
            );
            if variant == WbVariant::Ai {
                env.insert(
                    CODEBUDDY_BASE_URL.to_string(),
                    json!(AI_CLI_OPENAI_BASE_URL),
                );
            }
        }
    }

    let content = serde_json::to_string_pretty(&value)
        .map_err(|error| RunError::internal(format!("序列化 CodeBuddy CLI settings 失败：{error}")))?;
    if let Some(parent) = settings.parent() {
        std::fs::create_dir_all(parent).map_err(|error| {
            RunError::io_error(format!("创建 CodeBuddy CLI 配置目录失败：{error}"))
                .with_details(json!({ "settingsPath": settings.to_string_lossy() }))
        })?;
    }
    atomic_write(&settings, &content).map_err(|error| {
        RunError::io_error(format!("写入 CodeBuddy CLI settings.json 失败：{error}")).with_details(
            json!({ "settingsPath": settings.to_string_lossy() }),
        )
    })?;

    // 写后校验：拿磁盘上的值比对（与上游 `validate_persisted_env_token_at` 同口径）。
    let persisted = std::fs::read_to_string(&settings)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    let persisted_token = persisted
        .as_ref()
        .and_then(|value| value.get("env"))
        .and_then(|env| env.get(CODEBUDDY_AUTH_TOKEN))
        .and_then(Value::as_str)
        .map(strip_bearer)
        .unwrap_or_default();
    if persisted_token != token {
        // 回滚到写入前的内容（原来没有文件就删掉），不让 CLI 停在半成品状态。
        match &previous_text {
            Some(text) => {
                let _ = atomic_write(&settings, text);
            }
            None => {
                let _ = std::fs::remove_file(&settings);
            }
        }
        return Err(RunError::io_error(
            "CodeBuddy CLI settings.json 写后校验失败，已回滚",
        )
        .with_details(json!({ "settingsPath": settings.to_string_lossy() })));
    }

    progress(85, "正在检查 CLI 会话状态…");
    let live_session = codebuddy_cli::has_live_session(now_ms());
    let restart_requested = input.options.restart_enabled();

    progress(100, "CodeBuddy CLI 认证已更新");

    let note = if live_session {
        "已有 CLI 会话在运行，其进程仍持旧 token；请重启该会话（或用 ACP 重新加载）后生效"
    } else {
        "新开 CLI 会话即使用新账号"
    };

    Ok(json!({
        "ok": true,
        "target": "cli",
        "variant": variant.as_str(),
        "uidMasked": input.account.uid_masked(),
        "nickname": input.account.nickname.clone().unwrap_or_default(),
        "settingsPath": settings.to_string_lossy(),
        "tokenUpdated": true,
        "liveSession": live_session,
        "restartRequested": restart_requested,
        // 不杀 CLI 进程：Windows 上 CLI 跑在 node 里，按映像名杀会误伤其它 node 程序。
        // 该字段让主服务知道「本次没有强制重启客户端」。
        "clientClosed": false,
        "restartRequired": live_session,
        "note": note,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_path_lives_under_home() {
        let path = settings_path();
        assert!(path.ends_with(std::path::Path::new(SETTINGS_DIR).join(SETTINGS_FILE)));
    }
}
