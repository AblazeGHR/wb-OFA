//! 真实 core 路径的可控测试：用 `WB_SWITCH_HOME` 把家目录沙箱化，
//! 断言 sidecar 真的按 core 的格式写出了登录态文件 —— 但绝不碰真实客户端。
//!
//! `WB_SWITCH_HOME` 是 core 提供的家目录覆盖开关（`config::home_dir`），设置后
//! `~/.codebuddy`、`~/AppData/Local/CodeBuddyExtension/...` 全部落在临时目录下。
//! 它是进程级环境变量，因此本文件所有用例共用一把互斥锁串行执行。

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde_json::{json, Value};

use ofa_sidecar::model::{SwitchOptions, Target};
use ofa_sidecar::{SwitchInput, SwitchRequest};

use wb_switch_core::modules::auth_file;
use wb_switch_core::modules::variant::WbVariant;

const HOME_ENV_VAR: &str = "WB_SWITCH_HOME";

/// 串行化「改动家目录」的用例。
static HOME_LOCK: Mutex<()> = Mutex::new(());

/// 取锁并忽略中毒：某个用例 panic 不应该让其余用例连带失败。
fn lock_home() -> std::sync::MutexGuard<'static, ()> {
    HOME_LOCK.lock().unwrap_or_else(|error| error.into_inner())
}

struct TempHome {
    path: PathBuf,
}

impl TempHome {
    fn new(name: &str) -> Self {
        let path = std::env::temp_dir().join(format!(
            "ofa-sidecar-test-{name}-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir_all(&path).expect("创建临时家目录");
        std::env::set_var(HOME_ENV_VAR, &path);
        Self { path }
    }

    /// WorkBuddy 官方登录态目录（逐段拼接，与 core 生成的路径分隔符一致）。
    fn auth_dir(&self) -> PathBuf {
        self.path
            .join("AppData")
            .join("Local")
            .join("CodeBuddyExtension")
            .join("Data")
            .join("Public")
            .join("auth")
    }

    /// CLI 用户配置路径。
    fn cli_settings(&self) -> PathBuf {
        self.path.join(".codebuddy").join("settings.json")
    }
}

impl Drop for TempHome {
    fn drop(&mut self) {
        std::env::remove_var(HOME_ENV_VAR);
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

fn input(target: Target, variant: &str, token: &str, restart: bool) -> SwitchInput {
    let request: SwitchRequest = serde_json::from_value(json!({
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
                "auth": {"accessToken": token, "domain": "www.codebuddy.cn", "tokenType": "Bearer"}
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

/// 直接构造 `SwitchInput`（跳过 `from_request` 的 target 校验），
/// 用于验证「未实现的目标在执行层被拒绝」。
fn raw_input(target: Target, variant: &str, token: &str) -> SwitchInput {
    let account = serde_json::from_value(json!({
        "id": "acc_test",
        "variant": variant,
        "accessToken": token
    }))
    .expect("账号体应能解析");
    SwitchInput {
        target,
        account,
        options: SwitchOptions { restart: Some(false) },
    }
}

fn read_json(path: &Path) -> Value {
    let text = std::fs::read_to_string(path).expect("读取文件");
    serde_json::from_str(&text).expect("文件应是 JSON")
}

// ---------------------------------------------------------------------------
// WorkBuddy
// ---------------------------------------------------------------------------

#[test]
fn workbuddy_switch_writes_login_file_and_clears_logout_marker() {
    let _guard = lock_home();
    let home = TempHome::new("workbuddy");

    // 断言路径与客户端真实布局一致（core 的 variant 定义）。
    let expected = home.auth_dir().join("workbuddy-desktop.info");
    assert_eq!(auth_file::auth_file_path(WbVariant::Cn), expected);

    std::fs::create_dir_all(expected.parent().unwrap()).expect("创建 auth 目录");
    std::fs::write(
        &expected,
        serde_json::to_string_pretty(&json!({
            "account": {"uid": "old-uid", "nickname": "旧账号"},
            "auth": {"accessToken": "old-access-token-value"},
            "allAccounts": [{"uid": "old-uid", "nickname": "旧账号"}],
        }))
        .unwrap(),
    )
    .expect("写入旧登录态");
    let marker = PathBuf::from(format!("{}.logged-out", expected.display()));
    std::fs::write(&marker, "logged-out").expect("写入退出标记");

    let token = "new-access-token-value";
    let result = ofa_sidecar::switch::dispatch(
        &input(Target::Workbuddy, "cn", token, false),
        &|_, _| {},
    )
    .expect("WorkBuddy 切号应成功");

    assert_eq!(result["ok"], true);
    assert_eq!(result["target"], "workbuddy");
    assert_eq!(result["variant"], "cn");
    assert_eq!(result["restart"], false);
    assert_eq!(result["uidMasked"], "u***1234");
    assert_eq!(
        Path::new(result["authFile"].as_str().expect("authFile")),
        expected
    );

    let written = read_json(&expected);
    assert_eq!(written["account"]["uid"], "uid-abcdef1234");
    assert_eq!(written["account"]["nickname"], "测试账号");
    assert_eq!(written["auth"]["accessToken"], token);
    // 旧账号必须保留在 allAccounts 里（客户端账号切换列表依赖它）。
    let accounts = written["allAccounts"].as_array().expect("allAccounts");
    assert_eq!(accounts.len(), 2, "{accounts:?}");
    // 退出标记必须清掉，否则客户端视作未登录。
    assert!(!marker.exists(), "退出标记应被清理");

    // 结果里不得出现凭据。
    let serialized = result.to_string();
    for secret in [token, "old-access-token-value", "refresh-token-for-tests"] {
        assert!(!serialized.contains(secret), "结果泄漏了 {secret}: {serialized}");
    }
}

#[test]
fn workbuddy_switch_is_idempotent_and_merges_by_uid() {
    let _guard = lock_home();
    let home = TempHome::new("workbuddy-idempotent");
    let auth_path = home.auth_dir().join("workbuddy-desktop.info");

    for token in ["first-token-value", "second-token-value"] {
        ofa_sidecar::switch::dispatch(&input(Target::Workbuddy, "cn", token, false), &|_, _| {})
            .expect("切号应成功");
    }

    let written = read_json(&auth_path);
    assert_eq!(written["auth"]["accessToken"], "second-token-value");
    // 同一个 uid 不会被追加成两条记录。
    assert_eq!(
        written["allAccounts"].as_array().map(|items| items.len()),
        Some(1)
    );
}

#[test]
fn workbuddy_ai_variant_writes_its_own_file() {
    let _guard = lock_home();
    let home = TempHome::new("workbuddy-ai");
    let ai_path = home.auth_dir().join("workbuddy-desktop-ai.info");
    assert_eq!(auth_file::auth_file_path(WbVariant::Ai), ai_path);

    let result = ofa_sidecar::switch::dispatch(
        &input(Target::Workbuddy, "ai", "ai-access-token-value", false),
        &|_, _| {},
    )
    .expect("国际版切号应成功");
    assert_eq!(result["variant"], "ai");
    assert!(ai_path.is_file(), "国际版应写自己的登录态文件");
    // 国内版文件不能被顺带创建。
    assert!(!home.auth_dir().join("workbuddy-desktop.info").exists());
}

// ---------------------------------------------------------------------------
// CodeBuddy CLI
// ---------------------------------------------------------------------------

#[cfg(windows)]
fn write_cli_settings(home: &TempHome, value: Value) -> PathBuf {
    let path = home.cli_settings();
    std::fs::create_dir_all(path.parent().unwrap()).expect("创建 .codebuddy");
    std::fs::write(&path, serde_json::to_string_pretty(&value).unwrap()).expect("写入 settings");
    path
}

#[cfg(windows)]
#[test]
fn cli_switch_updates_auth_token_and_preserves_other_settings() {
    let _guard = lock_home();
    let home = TempHome::new("cli");
    let path = write_cli_settings(
        &home,
        json!({
            "apiKeyHelper": "C:/tools/helper.cjs",
            "trustedDirectories": ["C:/work"],
            "env": {
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "CODEBUDDY_INTERNET_ENVIRONMENT": "internal"
            }
        }),
    );

    let token = "cli-access-token-value";
    let result = ofa_sidecar::switch::dispatch(&input(Target::Cli, "cn", token, false), &|_, _| {})
        .expect("CLI 切号应成功");
    assert_eq!(result["ok"], true);
    assert_eq!(result["tokenUpdated"], true);
    assert_eq!(result["settingsPath"], path.to_string_lossy().to_string());

    let written = read_json(&path);
    assert_eq!(written["env"]["CODEBUDDY_AUTH_TOKEN"], token);
    // 其它配置必须原样保留。
    assert_eq!(written["apiKeyHelper"], "C:/tools/helper.cjs");
    assert_eq!(written["trustedDirectories"][0], "C:/work");
    assert_eq!(written["env"]["HTTPS_PROXY"], "http://127.0.0.1:7890");
    assert_eq!(written["env"]["CODEBUDDY_INTERNET_ENVIRONMENT"], "internal");
    assert!(written["env"].get("CODEBUDDY_BASE_URL").is_none());

    let serialized = result.to_string();
    assert!(!serialized.contains(token), "结果泄漏了凭据: {serialized}");
}

#[cfg(windows)]
#[test]
fn cli_switch_refuses_cross_variant_switch() {
    let _guard = lock_home();
    let home = TempHome::new("cli-cross-variant");
    let path = write_cli_settings(
        &home,
        json!({
            "env": {
                "CODEBUDDY_INTERNET_ENVIRONMENT": "public",
                "CODEBUDDY_BASE_URL": "https://www.codebuddy.ai/v2"
            }
        }),
    );
    let before = std::fs::read_to_string(&path).unwrap();

    let error = ofa_sidecar::switch::dispatch(
        &input(Target::Cli, "cn", "cn-token-value-1234", false),
        &|_, _| {},
    )
    .expect_err("跨档位应被拒绝");
    assert_eq!(error.code, "not_supported");
    assert!(error.message.contains("跨档位"), "{}", error.message);
    // 被拒绝时不得改动原文件。
    assert_eq!(std::fs::read_to_string(&path).unwrap(), before);
}

#[cfg(windows)]
#[test]
fn cli_switch_reports_missing_client_and_broken_settings() {
    let _guard = lock_home();

    // 没有 .codebuddy 目录 = 未安装。
    {
        let _home = TempHome::new("cli-missing");
        let error = ofa_sidecar::switch::dispatch(
            &input(Target::Cli, "cn", "cli-token-value-1234", false),
            &|_, _| {},
        )
        .expect_err("未安装应失败");
        assert_eq!(error.code, "client_not_installed");
    }

    // settings.json 不是合法 JSON = 客户端状态异常，不得覆盖。
    {
        let home = TempHome::new("cli-broken");
        let path = home.cli_settings();
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(&path, "{ not json").unwrap();
        let error = ofa_sidecar::switch::dispatch(
            &input(Target::Cli, "cn", "cli-token-value-1234", false),
            &|_, _| {},
        )
        .expect_err("坏 JSON 应失败");
        assert_eq!(error.code, "client_state_error");
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "{ not json");
    }
}

// ---------------------------------------------------------------------------
// 平台闸门（只断言映射关系，不调用任何会写真实客户端的分派）
// ---------------------------------------------------------------------------

#[test]
fn platform_gate_matches_target_matrix() {
    // 这些 target 在当前平台未实现时必须返回 not_supported；
    // 实现了就只在沙箱里测（tests/switch_clients.rs），绝不在本文件里跑生产分派。
    for target in [Target::Ide, Target::Vscode, Target::Jetbrains, Target::All] {
        if !target.implemented() {
            let error = ofa_sidecar::switch::dispatch(
                &raw_input(target, "cn", "token-value-1234"),
                &|_, _| {},
            )
            .expect_err("未实现的目标应报 not_supported");
            assert_eq!(error.code, "not_supported");
        }
    }
}
