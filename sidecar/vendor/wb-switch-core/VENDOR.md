# vendor: wb-switch-core

本目录是 [`workbuddy-switch`](https://github.com/) 的 `crates/wb-switch-core` 的快照，**原样保留**，
只用于让 OFA 仓库自包含（`sidecar/Cargo.toml` 以 path 依赖引用这里）。

| 项 | 值 |
|---|---|
| crate 名 / 版本 | `wb-switch-core` 0.1.57 |
| 许可证 | MIT，见本目录 `LICENSE`（`Copyright (c) 2026 wb-switch`） |
| 复制来源 | `workbuddy-switch/crates/wb-switch-core` |
| 复制范围 | `Cargo.toml`、`src/**`、`tests/**`、`LICENSE`；不含 `target/`、`.git/` |

## 额外依赖：`sidecar/scripts/codebuddy-cli-helper.cjs`

`src/modules/codebuddy_cli.rs` 用 `include_str!("../../../../scripts/codebuddy-cli-helper.cjs")`
把上游**仓库级**脚本编进二进制。`include_str!` 按源文件位置解析，`vendor/wb-switch-core/src/modules/`
往上 4 级正好是 `sidecar/`，所以该文件必须原样放在 `sidecar/scripts/codebuddy-cli-helper.cjs`
（说明见 `sidecar/scripts/README.md`）。同步时不要漏掉它，否则编译直接失败：

```
error: couldn't read `vendor\wb-switch-core\src\modules\../../../../scripts/codebuddy-cli-helper.cjs`
```

同理 `sidecar/build.rs` 里读核心版本号的路径已改为 `vendor/wb-switch-core/Cargo.toml`。

## 约定

- **不要在这里直接改代码。** 需要修 bug 时先改上游 `workbuddy-switch`，再整体重新同步，
  否则下次同步会覆盖本地修改且难以发现。
- 同步方式（在 OFA 仓库根目录执行，`<src>` 指上游工作树）：

  ```powershell
  Remove-Item -Recurse -Force sidecar/vendor/wb-switch-core
  Copy-Item -Recurse <src>/crates/wb-switch-core sidecar/vendor/wb-switch-core
  Remove-Item -Recurse -Force sidecar/vendor/wb-switch-core/target, sidecar/vendor/wb-switch-core/.git -ErrorAction SilentlyContinue
  Copy-Item <src>/LICENSE sidecar/vendor/wb-switch-core/LICENSE
  Copy-Item <src>/scripts/codebuddy-cli-helper.cjs sidecar/scripts/codebuddy-cli-helper.cjs
  ```

  然后同步 `sidecar/Cargo.toml` 里注释的版本号、更新 `NOTICE.md`，再跑
  `CARGO_HOME=E:/rust/cargo cargo test`（在 `sidecar/` 下）确认。
- 上游 crate 的 `Cargo.toml` 没有 workspace 继承（依赖都写死版本），因此脱离上游 workspace
  可以独立编译。
