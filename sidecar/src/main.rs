//! OFA sidecar 可执行入口。
//!
//! 用法：
//! ```text
//! ofa-sidecar [--addr 127.0.0.1:7871] [--port 7871]
//! ```
//!
//! 只允许绑定回环地址：sidecar 会写客户端登录态、关重启客户端进程，绝不能对局域网暴露。

use std::net::{IpAddr, SocketAddr};
use std::process::ExitCode;

use ofa_sidecar::logging;
use ofa_sidecar::{router, AppState, ADDR_ENV_VAR, CORE_VERSION, DEFAULT_ADDR};

const USAGE: &str = "\
ofa-sidecar —— OFA 本机切号 sidecar（只绑回环）

用法: ofa-sidecar [选项]

选项:
  --addr <HOST:PORT>  监听地址，缺省 127.0.0.1:7871（只接受回环地址）
  --port <PORT>       等价于 --addr 127.0.0.1:<PORT>
  -h, --help          显示帮助
  -V, --version       显示版本

环境变量:
  OFA_SIDECAR_ADDR   监听地址（命令行优先）
";

/// 已解析的启动参数。
#[derive(Debug, PartialEq, Eq)]
enum Command {
    Serve(SocketAddr),
    Help,
    Version,
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let command = match resolve_command(&args, std::env::var(ADDR_ENV_VAR).ok()) {
        Ok(command) => command,
        Err(message) => {
            eprintln!("参数错误：{message}");
            eprint!("{USAGE}");
            return ExitCode::from(2);
        }
    };

    match command {
        Command::Help => {
            print!("{USAGE}");
            ExitCode::SUCCESS
        }
        Command::Version => {
            println!("ofa-sidecar {} (wb-switch-core {CORE_VERSION})", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        Command::Serve(addr) => serve(addr),
    }
}

fn serve(addr: SocketAddr) -> ExitCode {
    let runtime = match tokio::runtime::Builder::new_multi_thread().enable_all().build() {
        Ok(runtime) => runtime,
        Err(error) => {
            eprintln!("创建异步运行时失败：{error}");
            return ExitCode::FAILURE;
        }
    };
    runtime.block_on(async move {
        let listener = match tokio::net::TcpListener::bind(addr).await {
            Ok(listener) => listener,
            Err(error) => {
                eprintln!("绑定 {addr} 失败：{error}");
                return ExitCode::FAILURE;
            }
        };
        logging::info(&format!(
            "ofa-sidecar 启动：http://{addr}（wb-switch-core {CORE_VERSION}）"
        ));
        // 安全姿态必须在启动日志里说清楚：默认无鉴权只适合本机开发。
        if std::env::var(ofa_sidecar::security::TOKEN_ENV)
            .map(|value| !value.trim().is_empty())
            .unwrap_or(false)
        {
            logging::info("已启用 X-OFA-Sidecar-Token 鉴权（GET /health 除外）");
        } else {
            logging::warn(&format!(
                "未设置 {}：sidecar 无鉴权，仅限本机开发使用",
                ofa_sidecar::security::TOKEN_ENV
            ));
        }
        let app = router(AppState::production());
        let served = axum::serve(listener, app)
            .with_graceful_shutdown(shutdown_signal())
            .await;
        match served {
            Ok(()) => {
                logging::info("ofa-sidecar 已退出");
                ExitCode::SUCCESS
            }
            Err(error) => {
                logging::error(&format!("HTTP 服务异常结束：{error}"));
                ExitCode::FAILURE
            }
        }
    })
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
    logging::info("收到中断信号，准备退出");
}

/// 解析命令行（纯函数，便于单测）。
fn resolve_command(args: &[String], env_addr: Option<String>) -> Result<Command, String> {
    let mut addr: Option<String> = None;
    let mut port: Option<String> = None;
    let mut index = 0;
    while index < args.len() {
        let arg = args[index].as_str();
        match arg {
            "-h" | "--help" => return Ok(Command::Help),
            "-V" | "--version" => return Ok(Command::Version),
            "--addr" => {
                index += 1;
                addr = Some(
                    args.get(index)
                        .ok_or_else(|| "--addr 需要一个值".to_string())?
                        .clone(),
                );
            }
            "--port" => {
                index += 1;
                port = Some(
                    args.get(index)
                        .ok_or_else(|| "--port 需要一个值".to_string())?
                        .clone(),
                );
            }
            other if other.starts_with("--addr=") => {
                addr = Some(other.trim_start_matches("--addr=").to_string());
            }
            other if other.starts_with("--port=") => {
                port = Some(other.trim_start_matches("--port=").to_string());
            }
            other => return Err(format!("未知参数 {other}")),
        }
        index += 1;
    }

    let raw = match (addr, port) {
        (Some(_), Some(_)) => return Err("--addr 与 --port 不能同时使用".to_string()),
        (Some(addr), None) => addr,
        (None, Some(port)) => format!("127.0.0.1:{port}"),
        (None, None) => env_addr.unwrap_or_else(|| DEFAULT_ADDR.to_string()),
    };
    let addr: SocketAddr = raw
        .parse()
        .map_err(|_| format!("无法解析监听地址 {raw}（期望 HOST:PORT）"))?;
    if !is_loopback(addr.ip()) {
        return Err(format!(
            "只允许绑定回环地址，拒绝 {addr}（sidecar 会写客户端登录态，不能对外暴露）"
        ));
    }
    Ok(Command::Serve(addr))
}

fn is_loopback(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4.is_loopback(),
        IpAddr::V6(v6) => v6.is_loopback(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(items: &[&str]) -> Vec<String> {
        items.iter().map(|item| item.to_string()).collect()
    }

    #[test]
    fn defaults_to_loopback_7871() {
        let command = resolve_command(&[], None).unwrap();
        assert_eq!(
            command,
            Command::Serve("127.0.0.1:7871".parse::<SocketAddr>().unwrap())
        );
    }

    #[test]
    fn port_flag_builds_loopback_address() {
        let command = resolve_command(&args(&["--port", "7979"]), None).unwrap();
        assert_eq!(
            command,
            Command::Serve("127.0.0.1:7979".parse::<SocketAddr>().unwrap())
        );
    }

    #[test]
    fn addr_flag_and_equals_form_both_work() {
        assert_eq!(
            resolve_command(&args(&["--addr", "127.0.0.1:8080"]), None).unwrap(),
            Command::Serve("127.0.0.1:8080".parse::<SocketAddr>().unwrap())
        );
        assert_eq!(
            resolve_command(&args(&["--addr=127.0.0.1:8081"]), None).unwrap(),
            Command::Serve("127.0.0.1:8081".parse::<SocketAddr>().unwrap())
        );
    }

    #[test]
    fn env_addr_is_used_when_no_flag() {
        let command = resolve_command(&[], Some("127.0.0.1:9000".to_string())).unwrap();
        assert_eq!(
            command,
            Command::Serve("127.0.0.1:9000".parse::<SocketAddr>().unwrap())
        );
    }

    #[test]
    fn non_loopback_bindings_are_rejected() {
        let error = resolve_command(&args(&["--addr", "0.0.0.0:7871"]), None).unwrap_err();
        assert!(error.contains("回环"), "{error}");
        let error = resolve_command(&args(&["--addr", "192.168.1.5:7871"]), None).unwrap_err();
        assert!(error.contains("回环"), "{error}");
    }

    #[test]
    fn help_and_version_short_circuit() {
        assert_eq!(resolve_command(&args(&["-h"]), None).unwrap(), Command::Help);
        assert_eq!(
            resolve_command(&args(&["--version"]), None).unwrap(),
            Command::Version
        );
    }

    #[test]
    fn conflicting_or_incomplete_arguments_are_errors() {
        assert!(resolve_command(&args(&["--addr", "127.0.0.1:1", "--port", "2"]), None).is_err());
        assert!(resolve_command(&args(&["--addr"]), None).is_err());
        assert!(resolve_command(&args(&["--bogus"]), None).is_err());
    }
}
