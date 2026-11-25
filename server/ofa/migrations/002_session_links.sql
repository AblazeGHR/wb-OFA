-- OFA schema v2 —— 会话关联（sidecar POST /sessions/sync 的本地真源）。
--
-- 设计：
-- - 一组关联 = (client, source_account_id, source_session_id) 唯一；
-- - 每个副本 = (link_id, account_id) 唯一，记录目标会话 id 与上次同步的 baselineHash；
-- - baselineHash 缺失时 sidecar 走保守路径（只认纯前缀追加，否则 conflict），
--   所以这里允许 NULL；
-- - 删除关联只删这两张表，**不动任何会话数据**（会话在客户端里）。

CREATE TABLE session_links (
  id                TEXT PRIMARY KEY,          -- link_<ulid>
  client            TEXT NOT NULL,             -- workbuddy | ide | vscode
  source_account_id TEXT NOT NULL,
  source_session_id TEXT NOT NULL,
  title             TEXT NOT NULL DEFAULT '',
  baseline_hash     TEXT,                      -- 源侧基线（预留；同步按副本更新）
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  UNIQUE (client, source_account_id, source_session_id)
);

CREATE TABLE session_link_copies (
  link_id       TEXT NOT NULL REFERENCES session_links(id) ON DELETE CASCADE,
  account_id    TEXT NOT NULL,
  session_id    TEXT NOT NULL,
  baseline_hash TEXT,
  status        TEXT NOT NULL DEFAULT 'pending', -- pending|noop|appended|overwritten|conflict|failed
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (link_id, account_id)
);

CREATE INDEX idx_session_links_client ON session_links(client, updated_at DESC);
