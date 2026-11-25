//! ide / vscode / jetbrains / all 的沙箱测试。
//!
//! 三条铁律：
//! 1. 所有数据目录都由临时目录覆盖（`Deps { data_dir / config_root }`），**不碰真实客户端**；
//! 2. 进程侧一律注入 [`FakeControl`]：真实关闭/启动一次都不会发生；
//! 3. 只有 `all` 涉及 WorkBuddy / CLI 时才会改 `WB_SWITCH_HOME`（沙箱家目录），并串行执行。

use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};

use ofa_sidecar::model::Target;
use ofa_sidecar::switch::all;
use ofa_sidecar::switch::{ide, jetbrains, vscode};

use wb_switch_core::modules::vscode_cn_inject::{
    self, CODEBUDDY_CN_TARGET, CODEBUDDY_INTL_TARGET,
};

mod support;

use support::{
    make_input, read_secret_json, touch_state_db, write_local_state, FakeControl, TempDir,
};

const HOME_ENV_VAR: &str = "WB_SWITCH_HOME";

/// `WB_SWITCH_HOME` 是进程级环境变量：涉及它的用例串行执行。
static HOME_LOCK: Mutex<()> = Mutex::new(());

fn lock_home() -> std::sync::MutexGuard<'static, ()> {
    HOME_LOCK.lock().unwrap_or_else(|error| error.into_inner())
}

/// 建一个"IDE/编辑器已装好"的沙箱：数据目录 + Local State + 空 state.vscdb。
fn editor_sandbox(tag: &str) -> (TempDir, Arc<FakeControl>) {
    let dir = TempDir::new(tag);
    write_local_state(dir.path());
    touch_state_db(dir.path());
    (dir, Arc::new(FakeControl::idle()))
}

// ---------------------------------------------------------------------------
// CodeBuddy IDE
// ---------------------------------------------------------------------------

#[test]
fn ide_cn_writes_safe_storage_secret_for_cn_flavor() {
    let _guard = lock_home();
    let (dir, control) = editor_sandbox("ide-cn");
    let deps = ide::Deps {
        data_dir: Some(dir.path().to_path_buf()),
        control: control.clone(),
    };
    let token = "ide-access-token-value";
    let result = ide::run_with(&make_input(Target::Ide, "cn", token, false), &|_, _| {}, &deps)
        .expect("IDE 切号应成功");

    assert_eq!(result["ok"], true);
    assert_eq!(result["target"], "ide");
    assert_eq!(result["flavor"], "cn");
    assert_eq!(result["variant"], "cn");
    assert_eq!(
        result["secretKey"], "planning-genie.new.accessTokencn",
        "国内版必须写 CN secret key"
    );
    assert_eq!(result["backup"]["kind"], "in-memory");
    assert_eq!(result["restart"], false);
    assert_eq!(result["closedByUs"], false);
    assert_eq!(result["restartRequired"], true, "未重启时客户端需要重启才生效");

    // 解密读回：载荷就是 core 的 CN 会话 JSON 形态。
    let payload = read_secret_json(&CODEBUDDY_CN_TARGET, dir.path()).expect("应能读回 secret");
    assert_eq!(payload["token"], token);
    assert_eq!(payload["accessToken"], format!("uid-abcdef1234+{token}"));
    assert_eq!(payload["domain"], "www.codebuddy.cn");
    assert_eq!(payload["converted"], true);
    assert_eq!(payload["account"]["uid"], "uid-abcdef1234");
    // 只写了目标档位的 key。
    assert!(
        !vscode_cn_inject::has_secret_row_for(&CODEBUDDY_INTL_TARGET, Some(dir.path())).unwrap(),
        "国内版不应写国际版 key"
    );
    // 结果与日志都不含凭据。
    let serialized = result.to_string();
    assert!(!serialized.contains(token), "结果泄漏了 token: {serialized}");
    assert_eq!(control.closed(), 0);
}

#[test]
fn ide_ai_variant_writes_intl_key() {
    let _guard = lock_home();
    let (dir, control) = editor_sandbox("ide-ai");
    let deps = ide::Deps {
        data_dir: Some(dir.path().to_path_buf()),
        control,
    };
    let token = "ide-ai-access-token";
    let result = ide::run_with(&make_input(Target::Ide, "ai", token, false), &|_, _| {}, &deps)
        .expect("国际版 IDE 切号应成功");
    assert_eq!(result["flavor"], "intl");
    assert_eq!(
        result["secretKey"], "planning-genie.new.accessToken",
        "国际版必须写国际版 key"
    );
    let payload = read_secret_json(&CODEBUDDY_INTL_TARGET, dir.path()).expect("应能读回 secret");
    assert_eq!(payload["token"], token);
    assert_eq!(payload["domain"], "www.codebuddy.ai", "workbuddy.ai 要映射到 codebuddy.ai");
    assert!(!vscode_cn_inject::has_secret_row_for(&CODEBUDDY_CN_TARGET, Some(dir.path())).unwrap());
}

#[test]
fn ide_running_without_restart_is_refused_before_writing() {
    let _guard = lock_home();
    let dir = TempDir::new("ide-running");
    write_local_state(dir.path());
    let control = Arc::new(FakeControl::running());
    let deps = ide::Deps {
        data_dir: Some(dir.path().to_path_buf()),
        control: control.clone(),
    };
    let error = ide::run_with(
        &make_input(Target::Ide, "cn", "ide-access-token-value", false),
        &|_, _| {},
        &deps,
    )
    .expect_err("运行中且不重启必须拒绝");
    assert_eq!(error.code, "client_running");
    assert!(error.message.contains("正在运行"), "{}", error.message);
    // 关键：拒绝时不写文件（连 db 都不该被创建）。
    assert!(
        !dir.join(&["User", "globalStorage", "state.vscdb"]).exists(),
        "拒绝时不得写入 state.vscdb"
    );
    assert_eq!(control.closed(), 0);
}

#[test]
fn ide_restart_flow_closes_then_writes_then_relaunches() {
    let _guard = lock_home();
    let (dir, _) = editor_sandbox("ide-restart");
    let control = Arc::new(FakeControl::running());
    let deps = ide::Deps {
        data_dir: Some(dir.path().to_path_buf()),
        control: control.clone(),
    };
    let result = ide::run_with(
        &make_input(Target::Ide, "cn", "ide-access-token-value", true),
        &|_, _| {},
        &deps,
    )
    .expect("运行中 + restart=true 应成功");
    assert_eq!(result["closedByUs"], true);
    assert_eq!(result["restarted"], true);
    assert_eq!(result["restartRequired"], false);
    assert_eq!(control.closed(), 1);
    assert_eq!(control.relaunched(), 1);
    assert!(read_secret_json(&CODEBUDDY_CN_TARGET, dir.path()).is_some());
}

#[test]
fn ide_close_failure_does_not_write() {
    let _guard = lock_home();
    let dir = TempDir::new("ide-close-fail");
    write_local_state(dir.path());
    let deps = ide::Deps {
        data_dir: Some(dir.path().to_path_buf()),
        control: Arc::new(FakeControl::failing_close("退出确认框超时")),
    };
    let error = ide::run_with(
        &make_input(Target::Ide, "cn", "ide-access-token-value", true),
        &|_, _| {},
        &deps,
    )
    .expect_err("关闭失败必须报错");
    assert_eq!(error.code, "process_error");
    assert!(!dir.join(&["User", "globalStorage", "state.vscdb"]).exists());
}

#[test]
fn ide_requires_data_dir_and_local_state() {
    let _guard = lock_home();

    // 数据目录不存在 → client_not_installed（且不关闭客户端）。
    let missing = TempDir::new("ide-missing").join(&["nope"]);
    let control = Arc::new(FakeControl::running());
    let error = ide::run_with(
        &make_input(Target::Ide, "cn", "ide-access-token-value", true),
        &|_, _| {},
        &ide::Deps {
            data_dir: Some(missing),
            control: control.clone(),
        },
    )
    .expect_err("数据目录缺失应失败");
    assert_eq!(error.code, "client_not_installed");
    assert_eq!(control.prepare_calls.load(Ordering::SeqCst), 0, "校验失败不应触碰进程");

    // 数据目录在但没 Local State（= Safe Storage 密钥未生成）→ client_state_error。
    let dir = TempDir::new("ide-no-local-state");
    let error = ide::run_with(
        &make_input(Target::Ide, "cn", "ide-access-token-value", false),
        &|_, _| {},
        &ide::Deps {
            data_dir: Some(dir.path().to_path_buf()),
            control: Arc::new(FakeControl::idle()),
        },
    )
    .expect_err("缺 Local State 应失败");
    assert_eq!(error.code, "client_state_error");
    assert!(
        error.message.contains("Local State") || error.message.contains("Safe Storage"),
        "{}",
        error.message
    );
}

// ---------------------------------------------------------------------------
// VS Code 插件
// ---------------------------------------------------------------------------

#[test]
fn vscode_switch_writes_secret_and_merges_legacy_payload() {
    let _guard = lock_home();
    let (dir, control) = editor_sandbox("vscode");
    // 预置一份"旧版本客户端写下的"会话：含扩展私有键与另一个账号条目。
    let legacy = json!({
        "id": "Tencent-Cloud.coding-copilot",
        "legacyRootKey": "keep-me",
        "auth": {"scope": "legacy-scope", "sessionState": "legacy-state"},
        "accounts": [{"uid": "other-uid", "nickname": "另一个账号", "lastLogin": true}]
    });
    vscode_cn_inject::inject_secret_for(
        &vscode::VSCODE_TARGET,
        &legacy.to_string(),
        Some(dir.path()),
    )
    .expect("预置旧会话");

    let token = "vscode-access-token-value";
    let result = vscode::run_with(
        &make_input(Target::Vscode, "cn", token, false),
        &|_, _| {},
        &vscode::Deps {
            data_dir: Some(dir.path().to_path_buf()),
            control: control.clone(),
        },
    )
    .expect("VS Code 切号应成功");

    assert_eq!(result["ok"], true);
    assert_eq!(result["target"], "vscode");
    assert_eq!(result["existingSession"], true);
    assert_eq!(
        result["secretKey"], "Tencent-Cloud.coding-copilot.new.accessToken"
    );
    assert_eq!(result["backup"]["previousPresent"], true);

    let payload = read_secret_json(&vscode::VSCODE_TARGET, dir.path()).expect("应能读回 secret");
    assert_eq!(payload["token"], token);
    assert_eq!(payload["accessToken"], format!("uid-abcdef1234+{token}"));
    // 跨版本 merge：既有私有键、既有 auth 键、既有账号条目都要保留。
    assert_eq!(payload["legacyRootKey"], "keep-me");
    assert_eq!(payload["auth"]["scope"], "legacy-scope");
    assert_eq!(payload["auth"]["sessionState"], "legacy-state");
    let accounts = payload["accounts"].as_array().expect("accounts 数组");
    assert_eq!(accounts.len(), 2, "{accounts:?}");
    let other = accounts
        .iter()
        .find(|entry| entry["uid"] == "other-uid")
        .expect("旧账号条目必须保留");
    assert_eq!(other["lastLogin"], false);
    let current = accounts
        .iter()
        .find(|entry| entry["uid"] == "uid-abcdef1234")
        .expect("新账号条目必须写入");
    assert_eq!(current["lastLogin"], true);
    assert_eq!(control.closed(), 0);
}

#[test]
fn vscode_running_without_restart_does_not_touch_db() {
    let _guard = lock_home();
    let dir = TempDir::new("vscode-running");
    write_local_state(dir.path());
    let db = touch_state_db(dir.path());
    let before = std::fs::read(&db).expect("读取 db");

    let error = vscode::run_with(
        &make_input(Target::Vscode, "cn", "vscode-access-token-value", false),
        &|_, _| {},
        &vscode::Deps {
            data_dir: Some(dir.path().to_path_buf()),
            control: Arc::new(FakeControl::running()),
        },
    )
    .expect_err("运行中且不重启必须拒绝");
    assert_eq!(error.code, "client_running");
    assert_eq!(std::fs::read(&db).expect("读取 db"), before, "拒绝时不得改 db");
    assert!(!vscode_cn_inject::has_secret_row_for(&vscode::VSCODE_TARGET, Some(dir.path())).unwrap());
}

#[test]
fn vscode_restart_flow_relaunches_and_reports() {
    let _guard = lock_home();
    let (dir, _) = editor_sandbox("vscode-restart");
    let control = Arc::new(FakeControl::running());
    let result = vscode::run_with(
        &make_input(Target::Vscode, "cn", "vscode-access-token-value", true),
        &|_, _| {},
        &vscode::Deps {
            data_dir: Some(dir.path().to_path_buf()),
            control: control.clone(),
        },
    )
    .expect("运行中 + restart=true 应成功");
    assert_eq!(result["closedByUs"], true);
    assert_eq!(result["restarted"], true);
    assert_eq!(result["existingSession"], false);
    assert_eq!(control.closed(), 1);
    assert_eq!(control.relaunched(), 1);
}

#[test]
fn vscode_missing_data_dir_is_client_not_installed() {
    let _guard = lock_home();
    let missing = TempDir::new("vscode-missing").join(&["nope"]);
    let error = vscode::run_with(
        &make_input(Target::Vscode, "cn", "vscode-access-token-value", false),
        &|_, _| {},
        &vscode::Deps {
            data_dir: Some(missing),
            control: Arc::new(FakeControl::idle()),
        },
    )
    .expect_err("数据目录缺失应失败");
    assert_eq!(error.code, "client_not_installed");
}

// ---------------------------------------------------------------------------
// JetBrains
// ---------------------------------------------------------------------------

/// 建一个 JetBrains 配置根：两个装了插件的 IDE + 一个没装插件的（应被忽略）。
fn jetbrains_sandbox(tag: &str) -> TempDir {
    let root = TempDir::new(tag);
    for name in ["IntelliJIdea2025.3", "PyCharm2025.3"] {
        let plugin = root.join(&[name, "plugins", "coding-copilot-2.5.0"]);
        std::fs::create_dir_all(&plugin).expect("创建插件目录");
    }
    // 没装插件：不应被写入。
    std::fs::create_dir_all(root.join(&["IdeaIC2024.1", "plugins"])).expect("创建空 plugins");
    // 非受支持产品：目录名不匹配前缀。
    std::fs::create_dir_all(root.join(&["GoLand2025.3", "plugins", "coding-copilot-1.0"]))
        .expect("创建 GoLand 目录");
    root
}

#[test]
fn jetbrains_writes_every_plugin_ide_and_keeps_other_entries() {
    let _guard = lock_home();
    let root = jetbrains_sandbox("jetbrains");
    let control = Arc::new(FakeControl::idle());

    // 预置既有 secret-storage.xml：保留一个无关 Entry + 旧 token。
    let intellij = root.join(&["IntelliJIdea2025.3", "options"]);
    std::fs::create_dir_all(&intellij).unwrap();
    let legacy = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<application>\n  <component name=\"SecretStorage\">\n    <Scores>\n      <Entry key=\"keep.me\" value=\"keep-value\" />\n      <Entry key=\"Tencent-Cloud.coding-copilot.new.accessToken\" value=\"old-secret\" />\n    </Scores>\n  </component>\n</application>\n";
    std::fs::write(intellij.join("secret-storage.xml"), legacy).unwrap();

    let token = "jetbrains-access-token-value";
    let result = jetbrains::run_with(
        &make_input(Target::Jetbrains, "cn", token, false),
        &|_, _| {},
        &jetbrains::Deps {
            config_root: Some(root.path().to_path_buf()),
            control: control.clone(),
        },
    )
    .expect("JetBrains 切号应成功");

    assert_eq!(result["ok"], true);
    assert_eq!(result["target"], "jetbrains");
    let written = result["written"].as_array().expect("written 数组");
    assert_eq!(written.len(), 2, "两个装了插件的 IDE 都要写：{written:?}");

    // IntelliJ：无关 Entry 保留、目标 key 被 upsert。
    let intellij_xml =
        std::fs::read_to_string(intellij.join("secret-storage.xml")).expect("读取 xml");
    assert!(intellij_xml.contains("<Entry key=\"keep.me\" value=\"keep-value\" />"));
    assert!(!intellij_xml.contains("old-secret"));
    assert!(intellij_xml.contains("<component name=\"SecretStorage\">"));
    let entries = jetbrains::parse_secret_entries(&intellij_xml);
    let secret = entries
        .iter()
        .find(|(key, _)| key == "Tencent-Cloud.coding-copilot.new.accessToken")
        .map(|(_, value)| value.clone())
        .expect("目标 key 应存在");
    let payload: Value = serde_json::from_str(&secret).expect("secret 内容是 JSON");
    assert_eq!(payload["token"], token);
    assert_eq!(payload["accessToken"], format!("uid-abcdef1234+{token}"));

    // PyCharm：原文件不存在 → 新建，且只有一条 Entry。
    let pycharm_xml =
        std::fs::read_to_string(root.join(&["PyCharm2025.3", "options", "secret-storage.xml"]))
            .expect("读取 pycharm xml");
    assert_eq!(jetbrains::parse_secret_entries(&pycharm_xml).len(), 1);

    // 未装插件 / 非受支持产品不得被写。
    assert!(!root
        .join(&["IdeaIC2024.1", "options", "secret-storage.xml"])
        .exists());
    assert!(!root
        .join(&["GoLand2025.3", "options", "secret-storage.xml"])
        .exists());

    let serialized = result.to_string();
    assert!(!serialized.contains(token), "结果泄漏了 token: {serialized}");
    assert_eq!(control.closed(), 0);
}

#[test]
fn jetbrains_running_without_restart_keeps_files_untouched() {
    let _guard = lock_home();
    let root = jetbrains_sandbox("jetbrains-running");
    let options = root.join(&["IntelliJIdea2025.3", "options"]);
    std::fs::create_dir_all(&options).unwrap();
    let path = options.join("secret-storage.xml");
    std::fs::write(&path, "original").unwrap();

    let error = jetbrains::run_with(
        &make_input(Target::Jetbrains, "cn", "jetbrains-access-token-value", false),
        &|_, _| {},
        &jetbrains::Deps {
            config_root: Some(root.path().to_path_buf()),
            control: Arc::new(FakeControl::running()),
        },
    )
    .expect_err("运行中且不重启必须拒绝");
    assert_eq!(error.code, "client_running");
    assert_eq!(std::fs::read_to_string(&path).unwrap(), "original");
}

#[test]
fn jetbrains_restart_flow_relaunches() {
    let _guard = lock_home();
    let root = jetbrains_sandbox("jetbrains-restart");
    let control = Arc::new(FakeControl::running());
    let result = jetbrains::run_with(
        &make_input(Target::Jetbrains, "cn", "jetbrains-access-token-value", true),
        &|_, _| {},
        &jetbrains::Deps {
            config_root: Some(root.path().to_path_buf()),
            control: control.clone(),
        },
    )
    .expect("运行中 + restart=true 应成功");
    assert_eq!(result["closedByUs"], true);
    assert_eq!(result["restarted"], true);
    assert_eq!(control.closed(), 1);
    assert_eq!(control.relaunched(), 1);
}

#[test]
fn jetbrains_without_plugin_reports_client_not_installed() {
    let _guard = lock_home();
    let root = TempDir::new("jetbrains-empty");
    std::fs::create_dir_all(root.join(&["IntelliJIdea2025.3", "plugins"])).unwrap();
    let error = jetbrains::run_with(
        &make_input(Target::Jetbrains, "cn", "jetbrains-access-token-value", false),
        &|_, _| {},
        &jetbrains::Deps {
            config_root: Some(root.path().to_path_buf()),
            control: Arc::new(FakeControl::idle()),
        },
    )
    .expect_err("没有插件应失败");
    assert_eq!(error.code, "client_not_installed");
    assert!(error.message.contains("插件"), "{}", error.message);
}

// ---------------------------------------------------------------------------
// all：扇出与部分失败聚合
// ---------------------------------------------------------------------------

/// 把五端都准备好的沙箱：临时家目录（workbuddy + cli）+ IDE / VS Code / JetBrains 目录。
struct AllSandbox {
    home: TempDir,
    ide: TempDir,
    vscode: TempDir,
    jetbrains: TempDir,
    ide_control: Arc<FakeControl>,
    vscode_control: Arc<FakeControl>,
    jetbrains_control: Arc<FakeControl>,
}

impl AllSandbox {
    fn new(tag: &str) -> Self {
        let home = TempDir::new(&format!("{tag}-home"));
        let cli_dir = home.join(&[".codebuddy"]);
        std::fs::create_dir_all(&cli_dir).unwrap();
        std::fs::write(
            cli_dir.join("settings.json"),
            serde_json::to_string_pretty(&json!({
                "env": {"CODEBUDDY_INTERNET_ENVIRONMENT": "internal", "HTTPS_PROXY": "http://127.0.0.1:7890"}
            }))
            .unwrap(),
        )
        .unwrap();

        let ide = TempDir::new(&format!("{tag}-ide"));
        write_local_state(ide.path());
        touch_state_db(ide.path());

        let vscode = TempDir::new(&format!("{tag}-vscode"));
        write_local_state(vscode.path());
        touch_state_db(vscode.path());

        let jetbrains = jetbrains_sandbox(&format!("{tag}-jetbrains"));

        Self {
            home,
            ide,
            vscode,
            jetbrains,
            ide_control: Arc::new(FakeControl::idle()),
            vscode_control: Arc::new(FakeControl::idle()),
            jetbrains_control: Arc::new(FakeControl::idle()),
        }
    }

    fn deps(&self) -> all::Deps {
        all::Deps {
            ide: ide::Deps {
                data_dir: Some(self.ide.path().to_path_buf()),
                control: self.ide_control.clone(),
            },
            vscode: vscode::Deps {
                data_dir: Some(self.vscode.path().to_path_buf()),
                control: self.vscode_control.clone(),
            },
            jetbrains: jetbrains::Deps {
                config_root: Some(self.jetbrains.path().to_path_buf()),
                control: self.jetbrains_control.clone(),
            },
        }
    }
}

fn entry<'a>(result: &'a Value, target: &str) -> &'a Value {
    result["results"]
        .as_array()
        .expect("results 数组")
        .iter()
        .find(|entry| entry["target"] == target)
        .unwrap_or_else(|| panic!("缺少 {target} 的结果: {result}"))
}

#[test]
fn all_reports_five_targets_in_order_and_all_done() {
    let _guard = lock_home();
    let sandbox = AllSandbox::new("all-ok");
    std::env::set_var(HOME_ENV_VAR, sandbox.home.path());

    let result = all::run_with(
        &make_input(Target::All, "cn", "all-access-token-value", false),
        &|_, _| {},
        &sandbox.deps(),
    )
    .expect("all 应返回聚合结果");
    std::env::remove_var(HOME_ENV_VAR);

    assert_eq!(result["target"], "all");
    assert_eq!(result["ok"], true, "{result}");
    assert_eq!(result["doneCount"], 5);
    assert_eq!(result["totalCount"], 5);
    let targets: Vec<&str> = result["results"]
        .as_array()
        .unwrap()
        .iter()
        .map(|entry| entry["target"].as_str().unwrap())
        .collect();
    assert_eq!(
        targets,
        vec!["workbuddy", "ide", "cli", "vscode", "jetbrains"],
        "扇出顺序固定"
    );
    for target in ["workbuddy", "ide", "cli", "vscode", "jetbrains"] {
        assert_eq!(entry(&result, target)["status"], "done", "{target}");
    }
    // restart=false：五端都会提示需要重启客户端才生效。
    assert_eq!(result["restartRequired"], true);

    // 五端各自真的写到了自己的沙箱里。
    assert!(sandbox
        .home
        .join(&["AppData", "Local", "CodeBuddyExtension", "Data", "Public", "auth"])
        .join("workbuddy-desktop.info")
        .is_file());
    assert!(read_secret_json(&CODEBUDDY_CN_TARGET, sandbox.ide.path()).is_some());
    assert!(read_secret_json(&vscode::VSCODE_TARGET, sandbox.vscode.path()).is_some());
    assert!(sandbox
        .jetbrains
        .join(&["IntelliJIdea2025.3", "options", "secret-storage.xml"])
        .is_file());
}

#[test]
fn all_continues_after_failures_and_aggregates_errors() {
    let _guard = lock_home();
    let sandbox = AllSandbox::new("all-partial");
    std::env::set_var(HOME_ENV_VAR, sandbox.home.path());

    // 让 JetBrains 目标缺失（插件目录被清掉）→ 该端失败，其余端继续。
    std::fs::remove_dir_all(sandbox.jetbrains.path()).unwrap();
    std::fs::create_dir_all(sandbox.jetbrains.path()).unwrap();

    let deps = sandbox.deps();
    let result = all::run_with(
        &make_input(Target::All, "cn", "all-access-token-value", false),
        &|_, _| {},
        &deps,
    )
    .expect("部分失败也要返回聚合结果");
    std::env::remove_var(HOME_ENV_VAR);

    assert_eq!(result["ok"], false, "有失败端时 ok 必须为 false");
    assert_eq!(result["doneCount"], 4);
    assert_eq!(entry(&result, "workbuddy")["status"], "done");
    assert_eq!(entry(&result, "ide")["status"], "done");
    assert_eq!(entry(&result, "cli")["status"], "done");
    assert_eq!(entry(&result, "vscode")["status"], "done");
    assert_eq!(entry(&result, "jetbrains")["status"], "error");
    assert_eq!(
        entry(&result, "jetbrains")["error"]["code"],
        "client_not_installed"
    );
    // 失败端不阻断已成功的端：IDE / VS Code 的写入仍然生效。
    assert!(read_secret_json(&CODEBUDDY_CN_TARGET, sandbox.ide.path()).is_some());
    assert!(read_secret_json(&vscode::VSCODE_TARGET, sandbox.vscode.path()).is_some());
    // restart=false：未重启的端都要提示需要重启客户端才生效。
    assert_eq!(result["restartRequired"], true);

    // 聚合结果里不得出现 token。
    let serialized = result.to_string();
    assert!(!serialized.contains("all-access-token-value"), "{serialized}");
}

#[test]
fn all_reports_error_when_every_client_is_missing() {
    let _guard = lock_home();
    // 家目录干净（没有 .codebuddy），三个客户端目录都指向不存在的路径。
    let home = TempDir::new("all-empty-home");
    std::env::set_var(HOME_ENV_VAR, home.path());
    let missing = TempDir::new("all-empty-missing");
    let deps = all::Deps {
        ide: ide::Deps {
            data_dir: Some(missing.join(&["ide"])),
            control: Arc::new(FakeControl::idle()),
        },
        vscode: vscode::Deps {
            data_dir: Some(missing.join(&["code"])),
            control: Arc::new(FakeControl::idle()),
        },
        jetbrains: jetbrains::Deps {
            config_root: Some(missing.join(&["jb"])),
            control: Arc::new(FakeControl::idle()),
        },
    };

    let result = all::run_with(
        &make_input(Target::All, "cn", "all-access-token-value", false),
        &|_, _| {},
        &deps,
    )
    .expect("全部失败也要返回聚合结果");
    std::env::remove_var(HOME_ENV_VAR);

    assert_eq!(result["ok"], false);
    assert_eq!(result["doneCount"], 1, "只有 WorkBuddy 能写（它不依赖已安装客户端）");
    for target in ["ide", "cli", "vscode", "jetbrains"] {
        assert_eq!(entry(&result, target)["status"], "error", "{target}");
        assert_eq!(
            entry(&result, target)["error"]["code"],
            "client_not_installed",
            "{target}"
        );
    }
}

#[test]
fn all_progress_is_monotonic() {
    let _guard = lock_home();
    let sandbox = AllSandbox::new("all-progress");
    std::env::set_var(HOME_ENV_VAR, sandbox.home.path());
    let seen: Arc<Mutex<Vec<u32>>> = Arc::new(Mutex::new(Vec::new()));
    let sink = seen.clone();
    let progress = move |percent: u32, _message: &str| {
        if let Ok(mut values) = sink.lock() {
            values.push(percent);
        }
    };
    let _ = all::run_with(
        &make_input(Target::All, "cn", "all-access-token-value", false),
        &progress,
        &sandbox.deps(),
    );
    std::env::remove_var(HOME_ENV_VAR);

    let values = seen.lock().expect("进度缓冲").clone();
    assert!(values.len() > 5, "应有分端进度：{values:?}");
    assert!(
        values.windows(2).all(|pair| pair[0] <= pair[1]),
        "进度必须单调不减：{values:?}"
    );
    assert_eq!(values.last().copied(), Some(100));
    assert!(values.iter().all(|value| *value <= 100));
}
