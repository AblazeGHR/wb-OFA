#!/usr/bin/env bash
# OFA sidecar 启动脚本（Git Bash / POSIX）
#
#   ./run.sh                 # 默认 127.0.0.1:7871
#   ./run.sh --port 7872     # 透传给二进制
#   ./run.sh --debug         # 用 debug 构建
#
# 依赖：cargo 在 PATH 上；本机约定的 CARGO_HOME 为 E:/rust/cargo。

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$script_dir"

if [[ -d "${OFA_CARGO_HOME:-E:/rust/cargo}" ]]; then
  export CARGO_HOME="${OFA_CARGO_HOME:-E:/rust/cargo}"
fi

profile="release"
bin="target/release/ofa-sidecar"
args=()
for arg in "$@"; do
  case "$arg" in
    --debug) profile="debug"; bin="target/debug/ofa-sidecar" ;;
    *) args+=("$arg") ;;
  esac
done

if [[ -x "$bin" || -x "$bin.exe" ]]; then
  exec "$bin" ${args[@]+"${args[@]}"}
fi

echo "[run] 构建 $bin ..."
if [[ "$profile" == "release" ]]; then
  cargo build --release
else
  cargo build
fi
exec "$bin" ${args[@]+"${args[@]}"}
