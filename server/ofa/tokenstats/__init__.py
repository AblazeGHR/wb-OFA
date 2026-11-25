"""本机 Token 统计（只读）：扫描 CodeBuddy CLI / WorkBuddy / IDE 会话日志。

设计要点（与 `refs` 里的 wb-switch `token_stats.rs` 同口径）：

- **只读**：只 `open(..., 'rb')` 读取会话文件，不写、不移动、不上传客户端数据；
- **不落正文**：解析时只取计数字段（input/output/cache）、时间戳、模型名、目录名；
  prompt / completion / reasoning 正文一律不读进内存，更不会进缓存或响应；
- **路径脱敏**：对外的项目字段只有目录名，且 `Users-*` / `home-*` / 以 `-` 开头的
  编码绝对路径一律替换为「未知项目」；缓存里只存相对路径的哈希与文件名，不存全路径；
- **增量**：缓存按文件记录 `mtimeNs + size + offset`，只解析追加的字节；文件被截断
  或改写则回到 0 重扫；
- **首扫慢**：全量扫描放在后台任务/线程里跑，API 只读内存快照。

模块划分：`usage`（字段映射）、`sources`（数据源与发现规则）、`scanner`（解析+缓存）、
`aggregate`（快照与查询）、`service`（生命周期与后台扫描）、`router`（HTTP）。
"""
