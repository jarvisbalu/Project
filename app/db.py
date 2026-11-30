"""SQLite storage. Reports are immutable snapshots: once a run is finalized, no snapshot row
can be updated or deleted (enforced by triggers, not just by convention).

SQLite keeps setup to zero for a student project. The table design maps 1:1 to PostgreSQL if
you move later."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  user_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analysis_runs (
  analysis_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id),
  executed_at TEXT NOT NULL,
  market_data_as_of TEXT NOT NULL,
  completed_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('Running','Completed','Partial','Failed')),
  holdings_source TEXT NOT NULL,
  reference_data_label TEXT NOT NULL,
  is_demo INTEGER NOT NULL DEFAULT 0,
  warnings_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
  analysis_id INTEGER PRIMARY KEY REFERENCES analysis_runs(analysis_id),
  total_value REAL NOT NULL,
  invested_value REAL NOT NULL,
  unrealized_pnl REAL NOT NULL,
  equity_like_pct REAL NOT NULL,
  data_confidence REAL NOT NULL,
  insights_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS holdings_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id),
  symbol TEXT NOT NULL, name TEXT NOT NULL, asset_class TEXT NOT NULL, sector TEXT NOT NULL,
  equity_like INTEGER NOT NULL, quantity REAL NOT NULL, avg_price REAL NOT NULL,
  last_price REAL NOT NULL, market_value REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id),
  asset_class TEXT NOT NULL, value REAL NOT NULL, pct REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sector_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id),
  sector TEXT NOT NULL, value REAL NOT NULL, exposure_pct REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS valuation_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id),
  sector TEXT NOT NULL, metric TEXT NOT NULL, current_value REAL, observed_on TEXT,
  percentile REAL, status TEXT NOT NULL, quality TEXT, n_obs INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS migration_recommendations (
  recommendation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_id INTEGER NOT NULL REFERENCES analysis_runs(analysis_id),
  scope TEXT NOT NULL CHECK (scope IN ('asset_class','sector')),
  name TEXT NOT NULL, current_pct REAL NOT NULL, target_text TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('Reduce','Accumulate','Hold','Review')),
  amount REAL, rationale TEXT NOT NULL
);

-- Filled in later (Phase 2): how did a past recommendation play out?
CREATE TABLE IF NOT EXISTS recommendation_outcomes (
  outcome_id INTEGER PRIMARY KEY AUTOINCREMENT,
  recommendation_id INTEGER NOT NULL REFERENCES migration_recommendations(recommendation_id),
  evaluation_date TEXT NOT NULL, outcome TEXT NOT NULL, note TEXT
);

CREATE INDEX IF NOT EXISTS ix_runs_executed ON analysis_runs(executed_at);
CREATE INDEX IF NOT EXISTS ix_runs_user ON analysis_runs(user_id, executed_at);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(user_id),
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, user_agent TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id);

-- One row per broker/MCP connection a user has set up. READ-ONLY use only.
-- secret_enc is Fernet-encrypted (bearer token); it is never returned by any API.
CREATE TABLE IF NOT EXISTS broker_connections (
  connection_id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(user_id),
  provider TEXT NOT NULL,            -- mock | mock_mcp | zerodha_kite | indmoney | custom
  label TEXT NOT NULL,
  transport TEXT NOT NULL,           -- builtin | mcp_http
  url TEXT,
  auth_type TEXT NOT NULL DEFAULT 'none',   -- none | bearer | oauth
  secret_enc TEXT,
  status TEXT NOT NULL DEFAULT 'disconnected',  -- disconnected|connecting|awaiting_authorization|connected|error
  status_detail TEXT,
  tools_json TEXT NOT NULL DEFAULT '[]',        -- [{name, description, allowed, reason}]
  is_active INTEGER NOT NULL DEFAULT 0,
  last_connected_at TEXT, last_sync_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conn_user ON broker_connections(user_id);

-- Latest holdings pulled from a connection (replaced on each sync). Reports copy what they
-- need into immutable snapshots, so replacing this cache never alters a saved report.
CREATE TABLE IF NOT EXISTS broker_holdings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  connection_id INTEGER NOT NULL REFERENCES broker_connections(connection_id),
  user_id INTEGER NOT NULL REFERENCES users(user_id),
  symbol TEXT NOT NULL, quantity REAL NOT NULL, avg_price REAL NOT NULL, last_price REAL NOT NULL,
  synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_bh_conn ON broker_holdings(connection_id);

-- Per-user target ranges that override the defaults in data/config.json. Saved reports keep the target text
-- they were produced with, so editing a target never changes an old report.
CREATE TABLE IF NOT EXISTS user_targets (
  user_id INTEGER NOT NULL REFERENCES users(user_id),
  asset_class TEXT NOT NULL,
  min_pct REAL NOT NULL, max_pct REAL NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, asset_class)
);
CREATE TABLE IF NOT EXISTS target_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL, asset_class TEXT NOT NULL, action TEXT NOT NULL,   -- set | reset
  old_min REAL, old_max REAL, new_min REAL, new_max REAL,                      -- old_* = the range in force before
  changed_at TEXT NOT NULL
);

-- Live state of each MCP connection. Kept in the database (not in process memory) so that it survives
-- serverless instances: the sign-in can start on one instance and finish on another. Tokens are Fernet-encrypted.
CREATE TABLE IF NOT EXISTS mcp_sessions (
  connection_id INTEGER PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'closed',
  detail TEXT NOT NULL DEFAULT '',
  tools_json TEXT NOT NULL DEFAULT '[]',
  auth_url TEXT,
  oauth_state TEXT, code_verifier_enc TEXT, token_endpoint TEXT, resource TEXT, redirect_uri TEXT,
  client_info_enc TEXT, tokens_enc TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_mcp_state ON mcp_sessions(oauth_state);

CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER, event TEXT NOT NULL, detail TEXT, created_at TEXT NOT NULL
);
"""

DEMO_EMAIL = "demo@spm.local"
DEMO_PASSWORD = "demo1234"   # local demo account only; created by init_db, change it if you share the app

SNAPSHOT_TABLES = (
    "portfolio_snapshots", "holdings_snapshots", "asset_snapshots", "sector_snapshots",
    "valuation_snapshots", "migration_recommendations",
)


def _triggers() -> str:
    parts = []
    for t in SNAPSHOT_TABLES:
        parts.append(f"""
CREATE TRIGGER IF NOT EXISTS {t}_no_update BEFORE UPDATE ON {t}
BEGIN SELECT RAISE(ABORT, 'report snapshots are immutable'); END;
CREATE TRIGGER IF NOT EXISTS {t}_no_delete BEFORE DELETE ON {t}
BEGIN SELECT RAISE(ABORT, 'report snapshots are immutable'); END;""")
    parts.append("""
CREATE TRIGGER IF NOT EXISTS analysis_runs_final_lock BEFORE UPDATE ON analysis_runs
WHEN OLD.status <> 'Running'
BEGIN SELECT RAISE(ABORT, 'finalized analysis runs are immutable'); END;
CREATE TRIGGER IF NOT EXISTS analysis_runs_no_delete BEFORE DELETE ON analysis_runs
BEGIN SELECT RAISE(ABORT, 'analysis runs cannot be deleted'); END;""")
    return "\n".join(parts)


def connect(path: Path | str) -> sqlite3.Connection:
    # One connection per request, used sequentially; FastAPI may open and close it on different worker threads.
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate_users(conn: sqlite3.Connection) -> None:
    """v0.1 databases have users(user_id, name) only. Add the login columns in place."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
    for col, ddl in (("email", "TEXT"), ("password_hash", "TEXT"), ("created_at", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON users(email)")
    bh = {r["name"] for r in conn.execute("PRAGMA table_info(broker_holdings)")}
    for col in ("name", "category", "via"):   # added in v0.2.1 / v0.3
        if col not in bh:
            conn.execute(f"ALTER TABLE broker_holdings ADD COLUMN {col} TEXT")
    bc = {r["name"] for r in conn.execute("PRAGMA table_info(broker_connections)")}
    if "dedupe_held_at" not in bc:            # v0.3.1: skip aggregator rows that duplicate an included broker (on by default)
        conn.execute("ALTER TABLE broker_connections ADD COLUMN dedupe_held_at INTEGER NOT NULL DEFAULT 1")
    if "fields_json" not in bc:               # field names (never values) the holdings tool returned, for diagnostics
        conn.execute("ALTER TABLE broker_connections ADD COLUMN fields_json TEXT NOT NULL DEFAULT '[]'")


def init_db(path: Path | str) -> None:
    from datetime import datetime, timezone
    from app.security import hash_password

    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        _migrate_users(conn)
        conn.executescript(_triggers())
        # Demo account. Existing v0.1 history (user 1) is adopted by it so it is not orphaned.
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = conn.execute("SELECT user_id, email FROM users WHERE user_id=1").fetchone()
        if row is None:
            conn.execute("INSERT INTO users(user_id, name, email, password_hash, created_at) VALUES (1,'Demo user',?,?,?)",
                         (DEMO_EMAIL, hash_password(DEMO_PASSWORD), now))
        elif row["email"] is None:
            conn.execute("UPDATE users SET name='Demo user', email=?, password_hash=?, created_at=? WHERE user_id=1",
                         (DEMO_EMAIL, hash_password(DEMO_PASSWORD), now))
        conn.commit()
    finally:
        conn.close()
