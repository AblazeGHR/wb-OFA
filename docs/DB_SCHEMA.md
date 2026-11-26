# 数据库 Schema（SQLite，WAL）

文件：`data/ofa.db`。所有时间存 ISO 8601 字符串（本地时区 +08:00），由应用层统一生成。
迁移：`schema_version` 表 + 顺序 SQL 迁移，启动时自动执行；禁止破坏性迁移。

## accounts

```sql
CREATE TABLE accounts (
  id                      TEXT PRIMARY KEY,          -- acc_<ulid>
  variant                 TEXT NOT NULL,             -- cn | ai
  nickname                TEXT NOT NULL DEFAULT '',
  uid_hash                TEXT NOT NULL,             -- sha256(variant + ':' + uid)
  uid_masked              TEXT NOT NULL DEFAULT '',
  enterprise_id           TEXT,
  status                  TEXT NOT NULL DEFAULT 'active', -- active|expired|need_relogin|disabled
  token_expires_at        TEXT,
  last_checkin_at         TEXT,
  credits_remaining       INTEGER,
  credits_capacity        INTEGER,
  credits_soonest_expire_at TEXT,
  credits_updated_at      TEXT,
  credits_error           TEXT,
  created_at              TEXT NOT NULL,
  updated_at              TEXT NOT NULL,
  UNIQUE (variant, uid_hash)
);
```

## account_secrets

```sql
CREATE TABLE account_secrets (
  account_id  TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
  cipher      BLOB NOT NULL,        -- DPAPI 加密后的 JSON
  format      TEXT NOT NULL DEFAULT 'json-v1',
  updated_at  TEXT NOT NULL
);
```

明文 JSON 结构（仅内存中出现）：`{accessToken, refreshToken, expiresAt, domain, uid, enterpriseId, raw}`。

## login_flows

```sql
CREATE TABLE login_flows (
  id          TEXT PRIMARY KEY,     -- flow_<ulid>
  variant     TEXT NOT NULL,
  status      TEXT NOT NULL,        -- pending|scanned|confirmed|expired|error|cancelled
  state_json  TEXT NOT NULL,        -- 设备码/轮询参数，必要时加密
  account_id  TEXT,
  error       TEXT,
  created_at  TEXT NOT NULL,
  expires_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX idx_login_flows_variant_status ON login_flows(variant, status);
```

## jobs

```sql
CREATE TABLE jobs (
  id          TEXT PRIMARY KEY,     -- job_<ulid>
  type        TEXT NOT NULL,        -- credits.refresh|switch.run|checkin.run|...
  status      TEXT NOT NULL,        -- queued|running|done|error|cancelled
  progress    INTEGER NOT NULL DEFAULT 0,
  total       INTEGER NOT NULL DEFAULT 0,
  message     TEXT NOT NULL DEFAULT '',
  result_json TEXT,
  error_json  TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  finished_at TEXT
);
CREATE INDEX idx_jobs_status_created ON jobs(status, created_at DESC);
```

## credit_snapshots

```sql
CREATE TABLE credit_snapshots (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id        TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  remaining         INTEGER,
  capacity          INTEGER,
  soonest_expire_at TEXT,
  source            TEXT NOT NULL,   -- billing|status|manual
  fetched_at        TEXT NOT NULL
);
CREATE INDEX idx_credit_snapshots_account_time ON credit_snapshots(account_id, fetched_at DESC);
```

## credit_events（余额变动流水）

```sql
CREATE TABLE credit_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id  TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  delta       INTEGER NOT NULL,
  before      INTEGER,
  after       INTEGER,
  reason      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);
```

## checkin_logs

```sql
CREATE TABLE checkin_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id  TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL,        -- checkin|travel|active|keepalive
  status      TEXT NOT NULL,        -- ok|already|failed|skipped
  message     TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);
```

## api_keys（M3）

```sql
CREATE TABLE api_keys (
  id               TEXT PRIMARY KEY,   -- key_<ulid>
  name             TEXT NOT NULL,
  key_hash         TEXT NOT NULL UNIQUE, -- sha256
  prefix           TEXT NOT NULL,        -- 前 8 位，用于展示
  variant_limit    TEXT,                 -- cn|ai|NULL
  expires_at       TEXT,
  max_ips          INTEGER,
  ip_allowlist_json TEXT,
  model_allowlist_json TEXT,
  token_quota      INTEGER,
  tokens_used      INTEGER NOT NULL DEFAULT 0,
  disabled         INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  last_used_at     TEXT
);
```

## api_key_ips（M3）

```sql
CREATE TABLE api_key_ips (
  key_id     TEXT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
  ip         TEXT NOT NULL,
  first_seen TEXT NOT NULL,
  last_seen  TEXT NOT NULL,
  PRIMARY KEY (key_id, ip)
);
```

## request_logs（M3，保留 90 天）

```sql
CREATE TABLE request_logs (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  ts                TEXT NOT NULL,
  key_id            TEXT,
  account_id        TEXT,
  protocol          TEXT NOT NULL,   -- chat|responses|messages
  model             TEXT,
  status_code       INTEGER,
  first_token_ms    INTEGER,
  total_ms          INTEGER,
  prompt_tokens     INTEGER,
  completion_tokens INTEGER,
  credit            INTEGER,
  cache_hit         INTEGER,
  client_ip         TEXT,
  error_code        TEXT
);
CREATE INDEX idx_request_logs_ts ON request_logs(ts DESC);
CREATE INDEX idx_request_logs_key_ts ON request_logs(key_id, ts DESC);
```

## usage_daily / usage_hourly（M3）

```sql
CREATE TABLE usage_daily (
  day         TEXT NOT NULL,         -- YYYY-MM-DD
  key_id      TEXT NOT NULL DEFAULT '',
  model       TEXT NOT NULL DEFAULT '',
  requests    INTEGER NOT NULL DEFAULT 0,
  tokens_in   INTEGER NOT NULL DEFAULT 0,
  tokens_out  INTEGER NOT NULL DEFAULT 0,
  credits     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, key_id, model)
);

CREATE TABLE usage_hourly (
  hour        TEXT NOT NULL,         -- YYYY-MM-DDTHH
  key_id      TEXT NOT NULL DEFAULT '',
  model       TEXT NOT NULL DEFAULT '',
  requests    INTEGER NOT NULL DEFAULT 0,
  tokens_in   INTEGER NOT NULL DEFAULT 0,
  tokens_out  INTEGER NOT NULL DEFAULT 0,
  credits     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (hour, key_id, model)
);
```

## settings

```sql
CREATE TABLE settings (
  key        TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
```

## audit_logs

```sql
CREATE TABLE audit_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  action      TEXT NOT NULL,
  actor       TEXT NOT NULL DEFAULT 'local',
  target      TEXT,
  ip          TEXT,
  detail_json TEXT,
  created_at  TEXT NOT NULL
);
CREATE INDEX idx_audit_logs_created ON audit_logs(created_at DESC);
```

## schema_version

```sql
CREATE TABLE schema_version (
  version    INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);
```

当前版本 `4`（v2 会话关联、v3 积分包明细、v4 调度运行留痕）。迁移脚本放 `server/ofa/migrations/`，按编号执行，事务内失败回滚。

## v2：会话关联

```sql
CREATE TABLE session_links (
  id                  TEXT PRIMARY KEY,   -- link_<ulid>
  client              TEXT NOT NULL,      -- workbuddy|ide|vscode
  source_account_id   TEXT NOT NULL,
  source_session_id   TEXT NOT NULL,
  title               TEXT NOT NULL DEFAULT '',
  baseline_hash       TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  UNIQUE (client, source_account_id, source_session_id)
);
CREATE INDEX idx_session_links_client_updated ON session_links(client, updated_at DESC);

CREATE TABLE session_link_copies (
  link_id       TEXT NOT NULL REFERENCES session_links(id) ON DELETE CASCADE,
  account_id    TEXT NOT NULL,
  session_id    TEXT NOT NULL,
  baseline_hash TEXT,
  status        TEXT NOT NULL DEFAULT '',
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (link_id, account_id)
);
```

## v3：积分包明细

```sql
ALTER TABLE accounts ADD COLUMN credits_packages_json TEXT;
```

存 `[{remaining,capacity,expireAt,label,status}]`（最多 100 条，只保留 remaining>0）；
`used/expiringSoon/expired` 在读取时计算，不入库。


## v4：调度运行留痕

```sql
CREATE TABLE scheduler_runs (
  task        TEXT NOT NULL,               -- checkin | keepalive | active
  slot_date   TEXT NOT NULL,               -- YYYY-MM-DD（本地时区）
  slot_time   TEXT NOT NULL,               -- HH:MM
  status      TEXT NOT NULL DEFAULT 'running', -- running|retrying|done|failed|skipped
  attempts    INTEGER NOT NULL DEFAULT 0,  -- 已使用的重试次数（最多 3）
  last_error  TEXT,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (task, slot_date, slot_time)
);
```

启动时只补「最近一个未完成槽」（6 小时内），更早的标 `skipped`；运行失败按
5/10/20 分钟退避重试，成功后 `done`，3 次重试仍失败则 `failed`。
