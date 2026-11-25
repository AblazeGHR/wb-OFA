-- OFA schema v1 —— 逐字对齐 docs/DB_SCHEMA.md。
-- 只建文档里出现的表，不额外发明表；M3 表（api_keys / request_logs / usage_*）一并建好，
-- 避免上线时再做破坏性迁移。

CREATE TABLE accounts (
  id                      TEXT PRIMARY KEY,
  variant                 TEXT NOT NULL,
  nickname                TEXT NOT NULL DEFAULT '',
  uid_hash                TEXT NOT NULL,
  uid_masked              TEXT NOT NULL DEFAULT '',
  enterprise_id           TEXT,
  status                  TEXT NOT NULL DEFAULT 'active',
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

CREATE TABLE account_secrets (
  account_id  TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
  cipher      BLOB NOT NULL,
  format      TEXT NOT NULL DEFAULT 'json-v1',
  updated_at  TEXT NOT NULL
);

CREATE TABLE login_flows (
  id          TEXT PRIMARY KEY,
  variant     TEXT NOT NULL,
  status      TEXT NOT NULL,
  state_json  TEXT NOT NULL,
  account_id  TEXT,
  error       TEXT,
  created_at  TEXT NOT NULL,
  expires_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX idx_login_flows_variant_status ON login_flows(variant, status);

CREATE TABLE jobs (
  id          TEXT PRIMARY KEY,
  type        TEXT NOT NULL,
  status      TEXT NOT NULL,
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

CREATE TABLE credit_snapshots (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id        TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  remaining         INTEGER,
  capacity          INTEGER,
  soonest_expire_at TEXT,
  source            TEXT NOT NULL,
  fetched_at        TEXT NOT NULL
);
CREATE INDEX idx_credit_snapshots_account_time ON credit_snapshots(account_id, fetched_at DESC);

CREATE TABLE credit_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id  TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  delta       INTEGER NOT NULL,
  before      INTEGER,
  after       INTEGER,
  reason      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);

CREATE TABLE checkin_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id  TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL,
  status      TEXT NOT NULL,
  message     TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);

CREATE TABLE api_keys (
  id               TEXT PRIMARY KEY,
  name             TEXT NOT NULL,
  key_hash         TEXT NOT NULL UNIQUE,
  prefix           TEXT NOT NULL,
  variant_limit    TEXT,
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

CREATE TABLE api_key_ips (
  key_id     TEXT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
  ip         TEXT NOT NULL,
  first_seen TEXT NOT NULL,
  last_seen  TEXT NOT NULL,
  PRIMARY KEY (key_id, ip)
);

CREATE TABLE request_logs (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  ts                TEXT NOT NULL,
  key_id            TEXT,
  account_id        TEXT,
  protocol          TEXT NOT NULL,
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

CREATE TABLE usage_daily (
  day         TEXT NOT NULL,
  key_id      TEXT NOT NULL DEFAULT '',
  model       TEXT NOT NULL DEFAULT '',
  requests    INTEGER NOT NULL DEFAULT 0,
  tokens_in   INTEGER NOT NULL DEFAULT 0,
  tokens_out  INTEGER NOT NULL DEFAULT 0,
  credits     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, key_id, model)
);

CREATE TABLE usage_hourly (
  hour        TEXT NOT NULL,
  key_id      TEXT NOT NULL DEFAULT '',
  model       TEXT NOT NULL DEFAULT '',
  requests    INTEGER NOT NULL DEFAULT 0,
  tokens_in   INTEGER NOT NULL DEFAULT 0,
  tokens_out  INTEGER NOT NULL DEFAULT 0,
  credits     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (hour, key_id, model)
);

CREATE TABLE settings (
  key        TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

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
