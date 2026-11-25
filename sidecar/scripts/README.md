# sidecar/scripts：上游 `workbuddy-switch/scripts/` 的镜像

这个目录**不是** OFA 自己的脚本目录（OFA 的构建/启动脚本在仓库根的 `scripts/`）。

`vendor/wb-switch-core/src/modules/codebuddy_cli.rs` 里有：

```rust
const STANDARD_HELPER: &str = include_str!("../../../../scripts/codebuddy-cli-helper.cjs");
```

`include_str!` 的相对路径是「相对源文件位置」解析的。源文件在
`vendor/wb-switch-core/src/modules/`，往上 4 级正好是 `sidecar/`，所以该文件必须落在
**`sidecar/scripts/codebuddy-cli-helper.cjs`**——这是 vendor 后唯一需要按原层级摆放的资源。

- 内容：上游 `workbuddy-switch/scripts/codebuddy-cli-helper.cjs`，**原样复制，不要改**；
- 作用：编译期被 `include_str!` 打进 sidecar 二进制（运行时写到
  `~/.codebuddy-rotate/`，作为 CodeBuddy CLI 的 apiKeyHelper），因此 dist 不依赖它；
- 重新 vendor 时一并复制，见 `vendor/wb-switch-core/VENDOR.md`。
