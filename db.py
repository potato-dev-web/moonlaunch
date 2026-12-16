import json
import sqlite3
import time

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,            -- uxento | vamp
  ext_id TEXT UNIQUE,              -- post id/url for dedupe
  raw TEXT,
  text TEXT,
  author TEXT,
  followers INTEGER,
  filter_pass INTEGER,
  triage TEXT,
  score TEXT,
  race_count INTEGER,
  decision TEXT,
  ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS launches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  candidate_id INTEGER,
  mint TEXT,
  name TEXT,
  ticker TEXT,
  dev_buy_sol REAL,
  tx_sigs TEXT,
  dry_run INTEGER,
  ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS outcomes (
  mint TEXT PRIMARY KEY,
  peak_mcap REAL,
  volume_1h REAL,
  volume_24h REAL,
  fees_earned_sol REAL DEFAULT 0,
  dev_pnl_sol REAL DEFAULT 0,
  graduated INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS txs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, sig TEXT, sol REAL, ok INTEGER, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shadow_eval (
  candidate_id INTEGER PRIMARY KEY,
  others TEXT,                     -- json: coins others launched on it
  peak_mcap REAL,
  volume_1h REAL,
  ts REAL
);
CREATE TABLE IF NOT EXISTS suggestions (   -- Uxento's own "token-suggestion-event" per tweet
  tweet_id TEXT PRIMARY KEY, handle TEXT, model TEXT, type TEXT, image_url TEXT, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS coins (          -- every new pump.fun coin from the free PumpPortal stream
  mint TEXT PRIMARY KEY, name TEXT, symbol TEXT, name_norm TEXT, sym_norm TEXT,
  creator TEXT, initial_buy_sol REAL, mcap0_sol REAL, uri TEXT, ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_coins_ts ON coins(ts);
CREATE TABLE IF NOT EXISTS coin_stats (      -- per-coin aggregates from the PumpApi trade stream (pump.fun coins)
  mint TEXT PRIMARY KEY, events INTEGER DEFAULT 0, buys INTEGER DEFAULT 0, sells INTEGER DEFAULT 0,
  buyers INTEGER DEFAULT 0, vol_sol REAL DEFAULT 0, vol_sol_first5 REAL DEFAULT 0, vol_sol_first15 REAL DEFAULT 0,
  peak_mcap_sol REAL DEFAULT 0, last_mcap_sol REAL DEFAULT 0,
  dev_bought_tokens REAL DEFAULT 0, dev_sold_tokens REAL DEFAULT 0, dev_sold_sol REAL DEFAULT 0,
  updated REAL
);
CREATE TABLE IF NOT EXISTS positions (        -- dev-buy holdings the exit rules watch
  mint TEXT PRIMARY KEY, candidate_id INTEGER, dev_buy_sol REAL, entry_mcap_sol REAL, created_ts REAL,
  sold50 INTEGER DEFAULT 0, sold_all INTEGER DEFAULT 0, dry_run INTEGER DEFAULT 1, proceeds_est_sol REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS usage (day TEXT, kind TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(day, kind));
CREATE TABLE IF NOT EXISTS rpc_calls (day TEXT PRIMARY KEY, n INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS eng_log (   -- likes/replies of every scored post at ~5 and ~30 min (does early growth predict hits?)
  candidate_id INTEGER, mark INTEGER, likes INTEGER, replies INTEGER, age_s INTEGER, ts REAL,
  PRIMARY KEY (candidate_id, mark)
);
CREATE TABLE IF NOT EXISTS llm_log (   -- one row per `claude -p` call: tokens as reported by the CLI
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, model TEXT, in_tok INTEGER, out_tok INTEGER,
  cache_create INTEGER, cache_read INTEGER, cost_usd REAL, dur_ms INTEGER, ok INTEGER DEFAULT 1
);
DROP VIEW IF EXISTS daily_pnl;
CREATE VIEW daily_pnl AS         -- real launches only; failed ones excluded. Create cost 0.003 (no dev buy) / 0.0052 (dev buy) as in config.create_cost.
SELECT day, SUM(dev_buy_sol + cc) AS spent, SUM(fees) AS fees, SUM(dev_part) AS dev_pnl,
       SUM(fees + dev_part - cc) AS net
FROM (SELECT date(l.ts, 'unixepoch', 'localtime') AS day, l.dev_buy_sol,
             CASE WHEN l.dev_buy_sol <= 0 THEN 0.003 ELSE 0.0052 END AS cc,
             COALESCE(oc.fees_earned_sol, 0) AS fees,
             CASE WHEN p.sold_all = 1 THEN COALESCE(oc.dev_pnl_sol, 0) ELSE -l.dev_buy_sol END AS dev_part
      FROM launches l LEFT JOIN outcomes oc ON oc.mint = l.mint LEFT JOIN positions p ON p.mint = l.mint
      WHERE l.dry_run = 0 AND COALESCE(l.status, 'ok') != 'failed')
GROUP BY day;
"""

_conn = None


def conn():
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        _add_missing_columns(_conn)
    return _conn


# Columns added after first release: CREATE TABLE IF NOT EXISTS never alters an existing table, so add them here.
_LATE_COLUMNS = {
    "launches": [("src_link", "INTEGER"),        # 1 if the source post URL went into the coin metadata
                 ("desc_len", "INTEGER"),        # length of the metadata description
                 ("wallet_launches", "INTEGER"),  # real launches from our wallet before this one (creator-history proxy)
                 ("status", "TEXT")],            # NULL/ok | pending (sent, not yet confirmed) | unknown (confirm timed out) | failed
    "positions": [("left_frac", "REAL")]        # share of the original dev position still held (NULL = derive from sold50)
}


def _add_missing_columns(c):
    for table, cols in _LATE_COLUMNS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def add_candidate(source, ext_id, raw, text, author, followers):
    """Insert a candidate; return its id, or None if already seen."""
    try:
        cur = conn().execute(
            "INSERT INTO candidates(source, ext_id, raw, text, author, followers, ts) VALUES(?,?,?,?,?,?,?)",
            (source, ext_id, json.dumps(raw), text, author, followers, time.time()),
        )
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def update_candidate(cid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    conn().execute(f"UPDATE candidates SET {cols} WHERE id=?", (*vals, cid))


def add_suggestion(tweet_id, handle, model, type_, image_url):
    conn().execute(
        "INSERT OR IGNORE INTO suggestions(tweet_id, handle, model, type, image_url, ts) VALUES(?,?,?,?,?,?)",
        (tweet_id, handle, model, type_, image_url, time.time()),
    )


def get_suggestion(tweet_id):
    return conn().execute("SELECT * FROM suggestions WHERE tweet_id=?", (str(tweet_id),)).fetchone()


def norm(s) -> str:
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


def add_coin(mint, name, symbol, creator, initial_buy_sol, mcap0_sol, uri):
    conn().execute(
        "INSERT OR IGNORE INTO coins VALUES(?,?,?,?,?,?,?,?,?,?)",
        (mint, name, symbol, norm(name), norm(symbol), creator, initial_buy_sol, mcap0_sol, uri, time.time()),
    )


def match_coins(name, ticker, keywords, since, until=None, limit=200):
    """Coins created in [since, until] on the same ticker, same name, or sharing a keyword."""
    n, t = norm(name), norm(ticker)
    conds, args = [], []
    if t:
        conds.append("sym_norm = ?"); args.append(t)
    if n:
        conds.append("name_norm = ?"); args.append(n)
    for kw in keywords:
        k = norm(kw)
        if len(k) >= 4:
            conds.append("(name_norm LIKE ? OR sym_norm LIKE ?)"); args += [f"%{k}%", f"%{k}%"]
    if not conds:
        return []
    sql = f"SELECT * FROM coins WHERE ts >= ? AND ts <= ? AND ({' OR '.join(conds)}) ORDER BY ts LIMIT ?"
    return conn().execute(sql, (since, until or time.time(), *args, limit)).fetchall()


def prune_coins(days=3):
    conn().execute("DELETE FROM coins WHERE ts < ?", (time.time() - days * 86400,))


def get_setting(key, default=None):
    r = conn().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_setting(key, value):
    conn().execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)", (key, str(value)))


def usage_add(kind: str, n: int = 1) -> int:
    """Persistent per-day counter (survives restarts, so caps can't be reset by restarting). Returns new total."""
    day = time.strftime("%Y-%m-%d")
    c = conn()
    c.execute("INSERT OR IGNORE INTO usage(day, kind, n) VALUES(?,?,0)", (day, kind))
    c.execute("UPDATE usage SET n = n + ? WHERE day=? AND kind=?", (n, day, kind))
    return c.execute("SELECT n FROM usage WHERE day=? AND kind=?", (day, kind)).fetchone()[0]


def log_llm(model: str, j: dict):
    """Record token usage from one `claude -p --output-format json` result. Never raises."""
    try:
        u = j.get("usage") or {}
        conn().execute(
            "INSERT INTO llm_log(ts, model, in_tok, out_tok, cache_create, cache_read, cost_usd, dur_ms, ok) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), model, u.get("input_tokens", 0), u.get("output_tokens", 0),
             u.get("cache_creation_input_tokens", 0), u.get("cache_read_input_tokens", 0),
             j.get("total_cost_usd", 0), j.get("duration_ms", 0), 0 if j.get("is_error") else 1))
    except Exception:
        pass


def usage_get(kind: str) -> int:
    r = conn().execute("SELECT n FROM usage WHERE day=? AND kind=?", (time.strftime("%Y-%m-%d"), kind)).fetchone()
    return r[0] if r else 0


def count_rpc(n=1):
    day = time.strftime("%Y-%m-%d")
    c = conn()
    c.execute("INSERT OR IGNORE INTO rpc_calls(day, n) VALUES(?, 0)", (day,))
    c.execute("UPDATE rpc_calls SET n = n + ? WHERE day = ?", (n, day))
    return c.execute("SELECT n FROM rpc_calls WHERE day=?", (day,)).fetchone()[0]


if __name__ == "__main__":
    conn()
    print("db ready:", config.DB_PATH)
