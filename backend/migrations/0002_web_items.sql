-- Web items collected through the WDCE engine (news, policy notices, AI web search sources).
CREATE TABLE web_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_name TEXT NOT NULL,
  url TEXT NOT NULL,
  url_normalized TEXT NOT NULL UNIQUE,
  content_hash TEXT NOT NULL,
  title TEXT NOT NULL,
  excerpt TEXT,                         -- only when the source policy allows excerpts
  published_at TEXT,
  category TEXT,
  ai_allowed INTEGER NOT NULL,          -- 1: may be given to AI summary, 0: 읽을거리(title/link only)
  policy TEXT NOT NULL,
  collected_at TEXT NOT NULL,
  expires_at TEXT,
  run_id TEXT
);
CREATE INDEX ix_web_items_hash ON web_items(content_hash);
CREATE INDEX ix_web_items_collected ON web_items(collected_at);

CREATE TABLE web_collect_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  source_name TEXT NOT NULL,
  started_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('SUCCESS','FAILED','POLICY_BLOCKED','DISABLED')),
  items INTEGER NOT NULL DEFAULT 0,
  duplicates INTEGER NOT NULL DEFAULT 0,
  permanent INTEGER,
  error_msg TEXT
)
