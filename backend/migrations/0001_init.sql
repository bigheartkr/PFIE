-- PFIE initial schema. KRW = INTEGER won; rates/decimals = TEXT; times = UTC ISO text.

-- Collection -------------------------------------------------------------
CREATE TABLE sources (
  source_id TEXT PRIMARY KEY,
  adapter TEXT NOT NULL,
  base_url TEXT NOT NULL,
  auth_env TEXT,                       -- name of env var holding the key, never the key
  allowed_use TEXT NOT NULL DEFAULT 'personal',
  refresh_hours INTEGER NOT NULL DEFAULT 24,
  timeout_s INTEGER NOT NULL DEFAULT 20,
  kind TEXT NOT NULL DEFAULT 'SNAPSHOT' CHECK (kind IN ('SNAPSHOT','TIMESERIES')),
  params_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','ACTIVE','DISABLED')),
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  note TEXT
);

CREATE TABLE runs (
  run_id TEXT PRIMARY KEY,
  mode TEXT NOT NULL CHECK (mode IN ('QUICK','INCREMENTAL','DEEP','FULL')),
  status TEXT NOT NULL CHECK (status IN ('READY','RUNNING','SUCCESS','PARTIAL','FAILED','CANCELLED')),
  started_at TEXT, finished_at TEXT, heartbeat_at TEXT,
  error TEXT,
  summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE run_steps (
  run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
  step TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('SUCCESS','PARTIAL','FAILED','SKIPPED')),
  finished_at TEXT NOT NULL,
  output_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (run_id, step)
);

CREATE TABLE collection_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
  source_id TEXT NOT NULL REFERENCES sources(source_id),
  started_at TEXT NOT NULL, finished_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('SUCCESS','PARTIAL','FAILED')),
  items INTEGER NOT NULL DEFAULT 0,
  error_code TEXT, error_msg TEXT
);

CREATE TABLE coverage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL REFERENCES sources(source_id),
  period_start TEXT NOT NULL, period_end TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('OK','MISSING','UNRECOVERABLE')),
  note TEXT,
  UNIQUE (source_id, period_start, period_end)
);

CREATE TABLE source_cursors (
  source_id TEXT PRIMARY KEY REFERENCES sources(source_id),
  last_success_at TEXT,
  last_period TEXT
);

-- Products ---------------------------------------------------------------
CREATE TABLE products (
  product_key TEXT PRIMARY KEY,
  source_id TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('DEPOSIT','SAVINGS','PARKING','CMA','RP','MMF','BOND','TRUST','FUND','ETF','REIT','GOLD','INSURANCE')),
  institution TEXT NOT NULL,
  name TEXT NOT NULL,
  join_way TEXT, special_conditions TEXT, join_deny TEXT, join_member TEXT,
  max_limit_krw INTEGER,
  principal_protected INTEGER,          -- 1/0/NULL(unknown)
  deposit_protected INTEGER,            -- 1/0/NULL(unknown)
  early_rate_ratio TEXT,                -- 중도해지 적용률 (fraction of base rate), NULL = 약관 확인 필요
  disclosed_on TEXT,
  source_url TEXT,
  first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
  sale_status TEXT NOT NULL DEFAULT 'ON_SALE'
);

CREATE TABLE product_options (
  product_key TEXT NOT NULL REFERENCES products(product_key) ON DELETE CASCADE,
  option_key TEXT NOT NULL,
  rate_type TEXT NOT NULL CHECK (rate_type IN ('S','M')),
  term_months INTEGER NOT NULL,
  base_rate TEXT NOT NULL,              -- fraction
  max_rate TEXT,
  reserve_type TEXT,                    -- 적금: F(정액)/S(자유)
  PRIMARY KEY (product_key, option_key)
);

CREATE TABLE product_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_key TEXT NOT NULL,
  disclosed_on TEXT, collected_at TEXT NOT NULL,
  raw_hash TEXT NOT NULL, parser_version TEXT NOT NULL,
  source_url TEXT, payload_json TEXT NOT NULL,
  UNIQUE (product_key, raw_hash)
);

CREATE TABLE product_changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  product_key TEXT NOT NULL,
  detected_at TEXT NOT NULL,
  field TEXT NOT NULL, old_value TEXT, new_value TEXT
);

CREATE TABLE series_points (
  source_id TEXT NOT NULL REFERENCES sources(source_id),
  series TEXT NOT NULL, period TEXT NOT NULL,
  value TEXT NOT NULL, unit TEXT,
  collected_at TEXT NOT NULL,
  PRIMARY KEY (source_id, series, period)
);

-- Ledger -----------------------------------------------------------------
CREATE TABLE members (
  member_id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  birth_year INTEGER NOT NULL, birth_month INTEGER NOT NULL DEFAULT 1,
  retire_on TEXT, pension_start_on TEXT
);

CREATE TABLE accounts (
  account_id TEXT PRIMARY KEY,
  institution TEXT NOT NULL,
  owner_member_id TEXT NOT NULL REFERENCES members(member_id),
  account_type TEXT NOT NULL CHECK (account_type IN ('BANK','SECURITIES','ISA','PENSION_SAVINGS','IRP','CMA','CASH','BUSINESS_EXPERIMENT')),
  currency TEXT NOT NULL DEFAULT 'KRW',
  restriction TEXT NOT NULL DEFAULT 'NONE' CHECK (restriction IN ('NONE','PENSION_LOCKED','MATURITY_LOCKED')),
  label TEXT
);

CREATE TABLE holdings (
  holding_id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(account_id),
  instrument_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  principal_krw INTEGER NOT NULL DEFAULT 0,
  quantity TEXT,
  valuation_krw INTEGER NOT NULL DEFAULT 0,
  valued_on TEXT,
  maturity_on TEXT,
  rate TEXT,
  principal_protected INTEGER,
  deposit_protected INTEGER,
  product_key TEXT
);

CREATE TABLE transactions (
  txn_id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(account_id),
  txn_on TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('DEPOSIT','WITHDRAW','TRANSFER_IN','TRANSFER_OUT','BUY','SELL','INTEREST','DIVIDEND','FEE','TAX','INCOME','EXPENSE')),
  amount_krw INTEGER NOT NULL,         -- signed effect on account cash
  fee_krw INTEGER NOT NULL DEFAULT 0,
  tax_krw INTEGER NOT NULL DEFAULT 0,
  category TEXT,
  currency TEXT NOT NULL DEFAULT 'KRW',
  transfer_id TEXT,
  holding_id TEXT,
  cost_basis_krw INTEGER,              -- for SELL: cost of units sold
  import_hash TEXT UNIQUE,
  memo TEXT
);
CREATE INDEX ix_txn_account_date ON transactions(account_id, txn_on);

CREATE TABLE balance_snapshots (
  account_id TEXT NOT NULL REFERENCES accounts(account_id),
  as_of TEXT NOT NULL,
  balance_krw INTEGER NOT NULL,
  PRIMARY KEY (account_id, as_of)
);

CREATE TABLE cashflow_rules (
  rule_id TEXT PRIMARY KEY,
  member_id TEXT REFERENCES members(member_id),
  direction TEXT NOT NULL CHECK (direction IN ('IN','OUT')),
  category TEXT NOT NULL,
  essential INTEGER NOT NULL DEFAULT 1,
  amount_krw INTEGER NOT NULL,
  frequency TEXT NOT NULL CHECK (frequency IN ('MONTHLY','YEARLY','ONCE')),
  start_on TEXT NOT NULL, end_on TEXT,
  base_year INTEGER,
  inflation_linked INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE goals (
  goal_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('EMERGENCY','RETIREMENT_LIVING','HOUSING_SWITCH','LONG_TERM','BUSINESS_EXPERIMENT')),
  target_krw INTEGER, cap_krw INTEGER,
  due_on TEXT, note TEXT
);

CREATE TABLE real_estate (            -- no address / unit number by design
  asset_id TEXT PRIMARY KEY,
  owner_member_id TEXT REFERENCES members(member_id),
  complex_name TEXT, region_code TEXT, area_m2 TEXT, floor INTEGER,
  est_value_krw INTEGER NOT NULL, valued_on TEXT NOT NULL,
  mortgage_krw INTEGER NOT NULL DEFAULT 0,
  holding_tax_krw_yearly INTEGER NOT NULL DEFAULT 0,
  upkeep_krw_yearly INTEGER NOT NULL DEFAULT 0
);

-- Tax rules ----------------------------------------------------------------
CREATE TABLE tax_rules (
  rule_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  jurisdiction TEXT NOT NULL DEFAULT 'KR',
  rule_type TEXT NOT NULL,
  effective_from TEXT NOT NULL,
  effective_to TEXT,
  source_url TEXT,
  verified_at TEXT,
  conditions_json TEXT NOT NULL DEFAULT '{}',
  parameters_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('DRAFT','VERIFIED','RETIRED')),
  note TEXT,
  PRIMARY KEY (rule_id, version)
);

-- Scenarios ----------------------------------------------------------------
CREATE TABLE scenarios (
  scenario_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  assumptions_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE scenario_runs (
  sim_run_id TEXT PRIMARY KEY,
  scenario_id TEXT NOT NULL REFERENCES scenarios(scenario_id),
  scenario_version INTEGER NOT NULL,
  input_hash TEXT NOT NULL,
  engine_version TEXT NOT NULL,
  created_at TEXT NOT NULL,
  summary_json TEXT NOT NULL
);

CREATE TABLE monthly_results (
  sim_run_id TEXT NOT NULL REFERENCES scenario_runs(sim_run_id) ON DELETE CASCADE,
  ym TEXT NOT NULL,
  income INTEGER NOT NULL, expense INTEGER NOT NULL, tax INTEGER NOT NULL,
  investment_return INTEGER NOT NULL, asset_conversion INTEGER NOT NULL,
  balance INTEGER NOT NULL, unfunded INTEGER NOT NULL,
  home_net INTEGER NOT NULL, real_balance INTEGER NOT NULL,
  PRIMARY KEY (sim_run_id, ym)
);

-- Ops --------------------------------------------------------------------
CREATE TABLE job_lock (
  name TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  acquired_at TEXT NOT NULL,
  heartbeat_at TEXT NOT NULL
);

CREATE TABLE reports (
  report_id TEXT PRIMARY KEY,
  run_id TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('DAILY','WEEKLY','MONTHLY')),
  created_at TEXT NOT NULL,
  path TEXT,
  content_md TEXT NOT NULL
);

CREATE TABLE alerts (
  alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
  alert_key TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  due_on TEXT,
  message TEXT NOT NULL,
  created_at TEXT NOT NULL,
  delivered_at TEXT
);

CREATE TABLE llm_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  provider TEXT NOT NULL,
  purpose TEXT NOT NULL,
  cost_krw INTEGER NOT NULL
);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  entity TEXT NOT NULL,
  entity_id TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE business_budget (        -- shared with ABOF: cap & spent only
  period TEXT PRIMARY KEY,            -- YYYY
  cap_krw INTEGER NOT NULL,
  spent_krw INTEGER NOT NULL DEFAULT 0,
  approved_at TEXT
);
