"""SQLite (WAL) para spans, presupuestos y estado de control."""
import os, sqlite3, threading

DB_PATH = os.getenv("VIGIA_DB", "vigia.db")
_lock = threading.Lock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")
_conn.executescript("""
CREATE TABLE IF NOT EXISTS spans(
  span_id TEXT PRIMARY KEY, trace_id TEXT, parent_id TEXT, name TEXT, kind TEXT,
  agent TEXT, namespace TEXT, mission_id TEXT, step_id TEXT, model TEXT,
  start_ts REAL, end_ts REAL, duration_ms REAL, status TEXT, error TEXT,
  tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, tokens_cached INTEGER DEFAULT 0,
  tokens_saved INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0, attrs TEXT);
CREATE INDEX IF NOT EXISTS ix_trace ON spans(trace_id);
CREATE INDEX IF NOT EXISTS ix_ts ON spans(start_ts);
CREATE INDEX IF NOT EXISTS ix_ns ON spans(namespace);
CREATE INDEX IF NOT EXISTS ix_agent ON spans(agent, start_ts);
CREATE TABLE IF NOT EXISTS budgets(scope TEXT PRIMARY KEY, max_usd REAL, max_tokens INTEGER, period TEXT DEFAULT 'day');
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, ts REAL, expires_at REAL, status TEXT,
  agent TEXT, action TEXT, namespace TEXT, mission_id TEXT, trace_id TEXT, rule TEXT, summary TEXT,
  nonce TEXT, decided_by TEXT, decided_at REAL, tg_chat TEXT, tg_msg INTEGER);
CREATE INDEX IF NOT EXISTS ix_appr ON approvals(status, expires_at);
CREATE TABLE IF NOT EXISTS control_state(agent TEXT PRIMARY KEY, status TEXT, reason TEXT,
  since REAL, until REAL, strikes INTEGER DEFAULT 0, manual INTEGER DEFAULT 0);
""")

def q(sql, args=()):
    with _lock: return [dict(r) for r in _conn.execute(sql, args).fetchall()]

def x(sql, args=()):
    with _lock: _conn.execute(sql, args); _conn.commit()

def xr(sql, args=()) -> int:
    """Ejecuta y devuelve filas afectadas (para actualizaciones atómicas tipo compare-and-set)."""
    with _lock:
        n = _conn.execute(sql, args).rowcount; _conn.commit(); return n
