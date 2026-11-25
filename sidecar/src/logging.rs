//! 脱敏日志。
//!
//! sidecar 会经手明文 access/refresh token，因此「日志里永不出现 token」不能靠自觉，
//! 而是靠这一层强制：
//!
//! - 任务开始时把本次请求涉及的所有凭据用 [`register_secrets`] 登记；
//! - 所有日志、任务进度文案、任务结果字符串都必须经过 [`redact`]；
//! - [`redact`] 会把登记中的每个凭据替换为 `<redacted>`；
//! - 任务结束时用 [`release_secrets`] 递减引用计数，凭据随最后一个任务一起离开内存。
//!
//! 用引用计数而不是「一次性全局清单」，是因为多个任务可能短暂并存：清空式实现会让
//! 后来的任务把前一个任务的登记抹掉，脱敏就失效了。
//!
//! 清单只在内存中，不写文件、不上报。输出目的地可被测试替换（[`install_sink`]）。

use std::sync::{Mutex, OnceLock};

/// 日志输出函数。
type Sink = Box<dyn Fn(&str) + Send + Sync>;

static SINK: OnceLock<Sink> = OnceLock::new();

/// 过短的字符串不登记：它们在正常文案里出现概率高，替换会制造噪音。
const MIN_SECRET_LEN: usize = 8;

/// 替换后的占位符。
pub const REDACTED: &str = "<redacted>";

#[derive(Default)]
struct Registry {
    /// (凭据, 引用计数)
    entries: Vec<(String, usize)>,
}

static SECRETS: OnceLock<Mutex<Registry>> = OnceLock::new();

fn registry() -> &'static Mutex<Registry> {
    SECRETS.get_or_init(|| Mutex::new(Registry::default()))
}

/// 替换日志输出目的地（仅测试使用；重复调用忽略后来的设置）。
pub fn install_sink(sink: impl Fn(&str) + Send + Sync + 'static) {
    let _ = SINK.set(Box::new(sink));
}

/// 登记一个凭据（引用计数 +1），之后的日志与任务文案里它都会被替换。
pub fn register_secret(secret: &str) {
    register_secrets([secret.to_string()]);
}

/// 批量登记。
pub fn register_secrets(secrets: impl IntoIterator<Item = String>) {
    let Ok(mut registry) = registry().lock() else {
        return;
    };
    for secret in secrets {
        for variant in secret_forms(&secret) {
            match registry
                .entries
                .iter_mut()
                .find(|(existing, _)| *existing == variant)
            {
                Some((_, count)) => *count += 1,
                None => registry.entries.push((variant, 1)),
            }
        }
    }
}

/// 释放登记（引用计数 -1，归零即移除）。必须在任务收尾时调用。
pub fn release_secrets(secrets: &[String]) {
    let Ok(mut registry) = registry().lock() else {
        return;
    };
    for secret in secrets {
        for variant in secret_forms(secret) {
            if let Some(position) = registry
                .entries
                .iter()
                .position(|(existing, _)| *existing == variant)
            {
                let (_, count) = &mut registry.entries[position];
                if *count <= 1 {
                    registry.entries.remove(position);
                } else {
                    *count -= 1;
                }
            }
        }
    }
}

/// 强制清空（测试与进程收尾用；正常运行由引用计数自然归零）。
pub fn clear_secrets() {
    if let Ok(mut registry) = registry().lock() {
        registry.entries.clear();
    }
}

/// 某个凭据需要被替换的形态：原文 + `Bearer ` 前缀形态。
fn secret_forms(secret: &str) -> Vec<String> {
    let trimmed = secret.trim();
    if trimmed.len() < MIN_SECRET_LEN {
        return Vec::new();
    }
    vec![trimmed.to_string(), format!("Bearer {trimmed}")]
}

/// 把文本里出现的已登记凭据替换成 [`REDACTED`]。
pub fn redact(text: &str) -> String {
    let mut out = text.to_string();
    let snapshot: Vec<String> = registry()
        .lock()
        .map(|registry| {
            let mut known: Vec<String> = registry
                .entries
                .iter()
                .filter(|(_, count)| *count > 0)
                .map(|(secret, _)| secret.clone())
                .collect();
            // 长的先替换，避免短凭据是长凭据子串时切坏。
            known.sort_by_key(|secret| std::cmp::Reverse(secret.len()));
            known
        })
        .unwrap_or_default();
    for secret in snapshot {
        if secret.is_empty() || !out.contains(&secret) {
            continue;
        }
        out = out.replace(&secret, REDACTED);
    }
    out
}

/// 深度清洗 JSON 里的字符串（任务结果兜底，避免结构化字段把凭据带出去）。
pub fn redact_json(value: &serde_json::Value) -> serde_json::Value {
    match value {
        serde_json::Value::String(text) => serde_json::Value::String(redact(text)),
        serde_json::Value::Array(items) => {
            serde_json::Value::Array(items.iter().map(redact_json).collect())
        }
        serde_json::Value::Object(map) => serde_json::Value::Object(
            map.iter()
                .map(|(key, value)| (redact(key), redact_json(value)))
                .collect(),
        ),
        other => other.clone(),
    }
}

fn write(level: &str, message: &str) {
    let line = format!("[{level}] {}", redact(message));
    match SINK.get() {
        Some(sink) => sink(&line),
        None => eprintln!("{line}"),
    }
}

/// 普通信息。
pub fn info(message: &str) {
    write("sidecar", message);
}

/// 警告。
pub fn warn(message: &str) {
    write("sidecar:warn", message);
}

/// 错误。
pub fn error(message: &str) {
    write("sidecar:error", message);
}

/// 当前时间（RFC 3339，带本地时区偏移），供 Job 时间戳使用。
pub fn now_iso() -> String {
    chrono::Local::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    /// 登记表是进程级全局状态，用例之间必须串行（否则互相 `clear_secrets` 会打架）。
    static TEST_LOCK: Mutex<()> = Mutex::new(());

    fn lock() -> std::sync::MutexGuard<'static, ()> {
        TEST_LOCK.lock().unwrap_or_else(|error| error.into_inner())
    }

    #[test]
    fn redact_replaces_registered_secret_including_bearer_form() {
        let _guard = lock();
        let secret = "plain-token-value".to_string();
        register_secrets([secret.clone()]);
        assert_eq!(
            redact("auth failed for plain-token-value"),
            "auth failed for <redacted>"
        );
        assert_eq!(redact("Bearer plain-token-value"), "<redacted>");
        release_secrets(&[secret]);
        assert_eq!(redact("plain-token-value"), "plain-token-value");
        clear_secrets();
    }

    #[test]
    fn short_strings_are_not_registered() {
        let _guard = lock();
        register_secret("short");
        assert_eq!(redact("short"), "short");
        clear_secrets();
    }

    #[test]
    fn registry_is_reference_counted() {
        let _guard = lock();
        let secret = "shared-secret-token".to_string();
        // 两个任务同时持有同一个凭据：其中一个释放后仍应脱敏。
        register_secrets([secret.clone()]);
        register_secrets([secret.clone()]);
        release_secrets(&[secret.clone()]);
        assert_eq!(redact("shared-secret-token"), REDACTED);
        release_secrets(&[secret]);
        assert_eq!(redact("shared-secret-token"), "shared-secret-token");
        clear_secrets();
    }

    #[test]
    fn redact_json_walks_nested_values() {
        let _guard = lock();
        let secret = "nested-secret-token".to_string();
        register_secrets([secret.clone()]);
        let value = serde_json::json!({
            "a": ["keep", "nested-secret-token"],
            "b": {"c": "prefix nested-secret-token suffix"},
        });
        let cleaned = redact_json(&value);
        let text = serde_json::to_string(&cleaned).unwrap();
        assert!(!text.contains("nested-secret-token"), "{text}");
        assert!(text.contains("keep"));
        release_secrets(&[secret]);
        clear_secrets();
    }

    #[test]
    fn longest_secret_wins_when_one_is_a_substring() {
        let _guard = lock();
        let short = "abcdefgh-token".to_string();
        let long = "abcdefgh-token-extended".to_string();
        register_secrets([short.clone(), long.clone()]);
        assert_eq!(redact("abcdefgh-token-extended"), REDACTED);
        release_secrets(&[short, long]);
        clear_secrets();
    }
}
