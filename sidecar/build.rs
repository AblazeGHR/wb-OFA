//! 构建脚本：从 path 依赖的 `wb-switch-core/Cargo.toml` 读出核心版本号，
//! 供 `/health` 的 `coreVersion` 使用。
//!
//! 只做一件事：解析 `[package] version`，避免在代码里写死一个必然漂移的常量。
//! 解析失败时降级为 `unknown`，不阻断构建。

use std::path::{Path, PathBuf};

/// 与 `Cargo.toml` 的 path 依赖保持一致：crate 已 vendor 进本仓库，
/// 不再指向同级的 `workbuddy-switch` 工作树（见 `vendor/wb-switch-core/VENDOR.md`）。
const CORE_TOML_RELATIVE: &str = "vendor/wb-switch-core/Cargo.toml";

fn main() {
    let manifest_dir = std::env::var("CARGO_MANIFEST_DIR").unwrap_or_else(|_| ".".to_string());
    let core_toml = PathBuf::from(&manifest_dir).join(CORE_TOML_RELATIVE);
    println!("cargo:rerun-if-changed={}", core_toml.display());
    // 顺带监听自身，保证改脚本后立即重跑。
    println!("cargo:rerun-if-changed=build.rs");

    let version = package_version(&core_toml).unwrap_or_else(|| "unknown".to_string());
    println!("cargo:rustc-env=WB_CORE_VERSION={version}");
}

/// 取 `Cargo.toml` 中第一个 `[package]` 段里的 `version = "..."`。
///
/// 手写解析而非引入 toml 依赖：这里只认一种极其稳定的写法，识别不到就走 `unknown`。
fn package_version(path: &Path) -> Option<String> {
    let text = std::fs::read_to_string(path).ok()?;
    let mut in_package = false;
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with('[') {
            in_package = trimmed == "[package]";
            continue;
        }
        if !in_package {
            continue;
        }
        let Some(rest) = trimmed.strip_prefix("version") else {
            continue;
        };
        let rest = rest.trim_start();
        let Some(rest) = rest.strip_prefix('=') else {
            continue;
        };
        let value = rest.trim().trim_matches('"').trim();
        if !value.is_empty() {
            return Some(value.to_string());
        }
    }
    None
}
