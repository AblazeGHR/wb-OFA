-- OFA schema v4 —— 调度运行留痕与补跑判定。
--
-- 每 (task, slot_date, slot_time) 一行：
--   status: running | retrying | done | failed | skipped
--   attempts: 已使用的「重试次数」（0 表示首跑；最多 3 次重试）
-- 启动时据此只补「最近一个未完成槽」（6 小时内），更早的标 skipped；
-- 失败按 5/10/20 分钟退避，避免停机后一次性把历史槽全部重放。

CREATE TABLE scheduler_runs (
  task        TEXT NOT NULL,               -- checkin | keepalive | active
  slot_date   TEXT NOT NULL,               -- YYYY-MM-DD（本地时区）
  slot_time   TEXT NOT NULL,               -- HH:MM
  status      TEXT NOT NULL DEFAULT 'running',
  attempts    INTEGER NOT NULL DEFAULT 0,
  last_error  TEXT,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (task, slot_date, slot_time)
);
