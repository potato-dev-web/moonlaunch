"""Theme memory (LOG-ONLY): did earlier pump.fun coins on this post's words run?

For each post that passes the rule filter we look up its distinctive words in the names/tickers of coins created in
the last THEME_DAYS days and record how many of those coins ran (>= 20 SOL volume and >= 20 buyers) or broke even.
The result goes to the `theme_log` table only; it changes no decision. After a few days, back-test it
(backtest/theme_eval.py) before letting it influence priority or score.
Local SQLite only: no LLM, no RPC, no network. Uses its own read-only connection, so it never blocks the main one."""
import collections
import json
import logging
import re
import sqlite3
import time

import config
import db

log = logging.getLogger("theme")
DAYS = 3
RUN_VOL, RUN_BUYERS, BREAKEVEN = 20.0, 20, 1.7
MAX_MINTS_PER_WORD = 300      # most recent coins kept per word
REFRESH_S = 30
WORD = re.compile(r"[a-z0-9]+")
STOP = {"coin", "token", "pump", "meme", "solana", "official", "the", "and", "for", "with", "memecoin", "fun", "this",
        "that", "just", "from", "have", "your", "about", "will", "what", "they", "when", "here", "more", "like", "https",
        "http", "com", "status", "inu", "baby", "king", "moon", "based", "real", "time", "first", "world", "life",
        "best", "love", "good", "money", "news", "breaking", "today", "video", "watch", "live", "update", "says"}

_idx: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=MAX_MINTS_PER_WORD))
_st = {"ro": None, "cursor": 0.0, "last": 0.0, "ready": False}


def _ro():
    if _st["ro"] is None:
        c = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True, timeout=5, check_same_thread=False)
        c.row_factory = sqlite3.Row
        _st["ro"] = c
    return _st["ro"]


def clean(text: str) -> str:
    """Drop quoted-tweet header lines: the display name line before an @handle line, @handle lines, '12K ·' stats."""
    lines = (text or "").splitlines()
    keep = []
    for i, ln in enumerate(lines):
        s = ln.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if s.startswith("@") or "·" in s or nxt.startswith("@") or re.fullmatch(r"-?\d+[smhd] ago|now|[\d.,]+[KMB]?", s, re.I):
            continue
        keep.append(ln)
    return "\n".join(keep)


def words(s: str) -> set[str]:
    return {w for w in WORD.findall((s or "").lower()) if len(w) >= 4 and not w.isdigit() and w not in STOP}


def _coin_keys(name: str, symbol: str) -> set[str]:
    keys = words(name)
    sym = (symbol or "").lower()
    if len(sym) >= 4 and sym.isalnum() and sym not in STOP:
        keys.add(sym)
    return keys


def _ingest(rows):
    for r in rows:
        for k in _coin_keys(r["name"], r["symbol"]):
            _idx[k].append((r["ts"], r["mint"]))
        _st["cursor"] = max(_st["cursor"], r["ts"])


def load():
    """Build the word index from the last DAYS days of coins. Safe to call in a thread."""
    t0 = time.time()
    try:
        rows = _ro().execute("SELECT mint, name, symbol, ts FROM coins WHERE ts > ? ORDER BY ts",
                             (time.time() - DAYS * 86400,)).fetchall()
        _ingest(rows)
        _st["ready"] = True
        _st["last"] = time.time()
        log.info("theme index: %d coins, %d words, %.1fs", len(rows), len(_idx), time.time() - t0)
        load_feed()
    except Exception:
        log.exception("theme index load failed")


def _refresh():
    if time.time() - _st["last"] < REFRESH_S:
        return
    _st["last"] = time.time()
    rows = _ro().execute("SELECT mint, name, symbol, ts FROM coins WHERE ts > ? ORDER BY ts", (_st["cursor"],)).fetchall()
    _ingest(rows)


def lookup(text: str, now: float | None = None) -> dict:
    """Per-word history for a post's words, plus the strongest one. Pure read."""
    if not _st["ready"]:
        return {}
    _refresh()
    now = now or time.time()
    out = []
    c = _ro()
    for w in words(clean(text)):
        dq = _idx.get(w)
        if not dq:
            continue
        mints = [m for ts, m in dq if ts <= now]
        if not mints:
            continue
        q = ",".join("?" * len(mints))
        st = c.execute(f"SELECT vol_sol, buyers FROM coin_stats WHERE mint IN ({q})", mints).fetchall()
        runners = sum(1 for s in st if s["vol_sol"] >= RUN_VOL and s["buyers"] >= RUN_BUYERS)
        be = sum(1 for s in st if s["vol_sol"] >= BREAKEVEN)
        out.append({"w": w, "coins": len(mints), "traded": len(st), "runners": runners, "be": be})
    if not out:
        return {}
    out.sort(key=lambda x: (-x["runners"], -x["be"], -x["coins"]))
    top = out[0]
    return {"top": top["w"], "coins": top["coins"], "runners": top["runners"], "be": top["be"],
            "any_runner_words": sum(1 for x in out if x["runners"]), "words": out[:8]}


def record(cid: int, text: str, ts: float | None = None):
    """Compute and store the theme feature for one post. Never raises."""
    try:
        r = lookup(text, ts)
        if not r:
            return
        db.conn().execute("INSERT OR REPLACE INTO theme_log(cid, ts, top_word, coins, runners, be, detail) VALUES(?,?,?,?,?,?,?)",
                          (cid, time.time(), r["top"], r["coins"], r["runners"], r["be"], json.dumps(r["words"])))
    except Exception:
        log.exception("theme record failed for #%s", cid)


def init_table():
    db.conn().execute("CREATE TABLE IF NOT EXISTS theme_log (cid INTEGER PRIMARY KEY, ts REAL, top_word TEXT, coins INTEGER, "
                      "runners INTEGER, be INTEGER, detail TEXT)")


# =====================================================================================================================
# v2 (16 Dec): theme HEAT, SATURATION, feed CORROBORATION, entity tag, category prior. All local: no LLM, no RPC.
# Back-test on 6.9k posts / 62k coins (backtest/theme2_eval.py, one day of data) showed the saturation sign is NOT what
# we assumed (a theme that already had a runner still produced runners), so every action below is OFF by default:
# the features are only written to the scored post (score JSON key "th") until the data shows a direction.
# =====================================================================================================================
import os

EVIDENCE_SOL = 5.0           # first-5-min volume that counts as early traction
MAX_COIN_KEY = 150          # a word on more coins than this (over the index window) is generic: ignore it
MAX_FEED_AUTHORS = 40       # a word posted by more distinct accounts than this in 24 h is generic: ignore it
CORR_WINDOW_S = 3600
_fidx: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=400))   # word -> (ts, author)


def observe_feed(text: str, author: str, ts: float | None = None):
    """Record one captured post for feed-side corroboration. Call for every post (kept or dropped)."""
    a = (author or "").lower()
    if a == "bot":
        return
    ts = ts or time.time()
    for w in words(clean(text)):
        _fidx[w].append((ts, a))


def load_feed():
    """Warm the feed index from the last 24 h of stored posts (so a restart does not reset corroboration)."""
    try:
        rows = _ro().execute("SELECT text, author, ts FROM candidates WHERE source='uxento' AND ts > ? ORDER BY ts",
                             (time.time() - 86400,)).fetchall()
        for r in rows:
            observe_feed(r["text"], r["author"], r["ts"])
        log.info("theme feed index: %d posts, %d words", len(rows), len(_fidx))
    except Exception:
        log.exception("theme feed load failed")


def theme_state(n30: int, n180: int, runners: int) -> str:
    """cold = nobody launched this theme in 3 h; warming/hot/crowded by coins in the last 30 min; runner = a coin on it
    already ran (>= 20 buyers and >= 10 SOL in its first 15 min) 15 min - 6 h ago."""
    if runners:
        return "runner"
    if not n180:
        return "cold"
    if n30 <= 3:
        return "warming"
    if n30 <= 10:
        return "hot"
    return "crowded"


def _ran(s) -> bool:
    return bool(s) and s["buyers"] >= RUN_BUYERS and ((s["vol_sol_first15"] or 0) >= 10 or (s["vol_sol"] or 0) >= RUN_VOL)


def assess(text: str, author: str = "", now: float | None = None, extra=()) -> dict:
    """Heat / saturation / corroboration for a post. `extra` = more strings whose words count as theme keys
    (the entity slug, the coin's name and ticker). Pure read; {} until the index is loaded."""
    if not _st["ready"]:
        return {}
    _refresh()
    now = now or time.time()
    ws = words(clean(text))
    for e in extra:
        ws |= words(str(e or "").replace("-", " "))
    keys = [k for k in ws if k in _idx and 0 < len(_idx[k]) <= MAX_COIN_KEY]
    m30, m180, old, ages = set(), set(), set(), {}
    for k in keys:
        for ts, m in _idx[k]:
            age = now - ts
            if age < 0 or age > 6 * 3600:
                continue
            ages[m] = age
            if age <= 1800:
                m30.add(m)
            if age <= 10800:
                m180.add(m)
            if age >= 300:
                old.add(m)
    runners, evidence = 0, None
    if old:
        old = list(old)[:400]
        q = ",".join("?" * len(old))
        rows = _ro().execute(f"SELECT mint, vol_sol, buyers, vol_sol_first15, vol_sol_first5 FROM coin_stats WHERE mint IN ({q})",
                             old).fetchall()
        for s in rows:
            if ages[s["mint"]] >= 900 and _ran(s):
                runners += 1
            # EVIDENCE: an earlier coin on the theme took >= 5 SOL in its first 5 min (known 5 min after it launched)
            if ages[s["mint"]] <= 3600 and (s["vol_sol_first5"] or 0) >= EVIDENCE_SOL:
                evidence = ages[s["mint"]] if evidence is None else min(evidence, ages[s["mint"]])
    me = (author or "").lower()
    accts = set()
    for k in ws:
        dq = _fidx.get(k)
        if not dq or len({a for _, a in dq}) > MAX_FEED_AUTHORS:
            continue
        accts |= {a for ts, a in dq if 0 <= now - ts <= CORR_WINDOW_S and a != me}
    return {"state": theme_state(len(m30), len(m180), runners), "n30": len(m30), "n180": len(m180),
            "runners": runners, "corr": len(accts), "keys": sorted(keys)[:6],
            "evidence_min": round(evidence / 60, 1) if evidence is not None else None,
            # earlier coins on the theme in the last hour (>= 3) and none of them took off
            "dud": evidence is None and len([a for a in ages.values() if a <= 3600]) >= 3}


def supply30(now: float | None = None) -> int:
    """ALL pump.fun coins created in the last 30 min (market-wide competition). 16 Dec, 1 day: hours with 800+ coins/h ran 0.5-1.1% of the
    time, hours with 150-300 coins/h 4-5% (backtest/hour_of_day.py): attention looks fixed, so a flood dilutes every coin."""
    now = now or time.time()
    return int(_ro().execute("SELECT COUNT(*) FROM coins WHERE ts > ?", (now - 1800,)).fetchone()[0])


def entity_accounts(slug: str, author: str = "", hours: float = 6, now: float | None = None) -> int:
    """Distinct OTHER accounts whose scored posts got the same entity tag in the last `hours` (the tag comes from the
    scorer, so 'jensen', 'nvidia' and 'NVDA' posts meet under one slug)."""
    if not slug:
        return 0
    now = now or time.time()
    r = db.conn().execute("SELECT COUNT(DISTINCT lower(author)) FROM candidates WHERE ts > ? AND lower(author) != ? "
                          "AND json_extract(score, '$.theme') = ?", (now - hours * 3600, (author or "").lower(), slug)).fetchone()
    return int(r[0] or 0)


_cat = {"t": 0.0, "stats": {}, "base": None, "n": 0}
CAT_DAYS, CAT_REFRESH_S, CAT_K = 14, 6 * 3600, 30


def _cat_refresh(now: float):
    """Runner rate per category over the last 14 days of tagged posts: a post 'ran' when any coin launched on its
    narrative (shadow_eval, 1 h window, dev buy <= 0.05 SOL) reached >= 20 SOL and >= 20 buyers."""
    rows = db.conn().execute(
        "SELECT json_extract(c.score,'$.category') AS cat, s.others FROM candidates c JOIN shadow_eval s ON s.candidate_id=c.id "
        "WHERE c.ts > ? AND json_extract(c.score,'$.category') IS NOT NULL", (now - CAT_DAYS * 86400,)).fetchall()
    st: dict[str, list[int]] = {}
    for r in rows:
        try:
            others = json.loads(r["others"] or "[]")
        except json.JSONDecodeError:
            continue
        ran = any((o.get("vol_sol") or 0) >= RUN_VOL and (o.get("buyers") or 0) >= RUN_BUYERS
                  and (o.get("dev_buy_sol") or 0) <= 0.05 for o in others)
        a = st.setdefault(r["cat"], [0, 0])
        a[0] += 1
        a[1] += int(ran)
    n = sum(v[0] for v in st.values())
    _cat.update(t=now, stats=st, n=n, base=(sum(v[1] for v in st.values()) / n) if n else None)


def category_prior(cat: str | None, now: float | None = None) -> dict | None:
    """Slow layer (weeks, not hours): the category's runner rate, shrunk toward the overall rate. None until there are
    >= 100 tagged posts overall. Tags only exist from the day the scorer started writing them."""
    if not cat:
        return None
    now = now or time.time()
    if now - _cat["t"] > CAT_REFRESH_S:
        try:
            _cat_refresh(now)
        except Exception:
            log.exception("category prior refresh failed")
            _cat["t"] = now
    if not _cat["n"] or _cat["n"] < 100 or _cat["base"] is None:
        return None
    n, r = _cat["stats"].get(cat, [0, 0])
    prior = (r + CAT_K * _cat["base"]) / (n + CAT_K)
    return {"cat": cat, "n": n, "rate": round(r / n, 4) if n else None, "prior": round(prior, 4), "base": round(_cat["base"], 4)}


# ---- actions: ALL OFF by default (no effect on any decision until the user/back-test turns one on)
def _parse_pts(s: str) -> dict:
    out = {}
    for part in (s or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            try:
                out[k.strip()] = int(v)
            except ValueError:
                pass
    return out


VETO_STATES = {s.strip() for s in os.getenv("THEME_VETO_STATES", "").split(",") if s.strip()}   # e.g. "runner,crowded"
STATE_PTS = _parse_pts(os.getenv("THEME_STATE_PTS", ""))                                         # e.g. "warming:5,hot:3"
CORR_MIN = int(os.getenv("THEME_CORR_MIN", "6"))
CORR_PTS = int(os.getenv("THEME_CORR_PTS", "0"))                                                 # points when corr >= CORR_MIN
ENTITY_MIN = int(os.getenv("THEME_ENTITY_MIN", "3"))
EVIDENCE_PTS = int(os.getenv("THEME_EVIDENCE_PTS", "0"))                                         # points when a theme coin showed early traction
DUD_VETO = os.getenv("THEME_DUD_VETO", "false").lower() == "true"                                # skip themes full of coins that went nowhere
SUPPLY_MAX = int(os.getenv("THEME_SUPPLY_MAX", "0"))                                             # skip when > N coins launched in 30 min (0 = off)
ENTITY_PTS = int(os.getenv("THEME_ENTITY_PTS", "0"))                                             # points when same-tag accounts >= ENTITY_MIN


def adjustment(th: dict) -> tuple[int, str | None]:
    """(score points, veto reason or None) for an assessed post. (0, None) unless an env switch is set."""
    if not th:
        return 0, None
    if th.get("state") in VETO_STATES:
        return 0, f"theme {th['state']} (n30={th.get('n30')}, runners={th.get('runners')})"
    if SUPPLY_MAX and th.get("supply30", 0) > SUPPLY_MAX:
        return 0, f"coin flood ({th['supply30']} coins in 30 min)"
    if DUD_VETO and th.get("dud"):
        return 0, f"theme dud ({th.get('n180')} earlier coins, none took off)"
    pts = STATE_PTS.get(th.get("state"), 0)
    if EVIDENCE_PTS and th.get("evidence_min") is not None:
        pts += EVIDENCE_PTS
    if CORR_PTS and th.get("corr", 0) >= CORR_MIN:
        pts += CORR_PTS
    if ENTITY_PTS and th.get("entity_accts", 0) >= ENTITY_MIN:
        pts += ENTITY_PTS
    return pts, None


def assess_scored(p: dict, sc: dict) -> dict:
    """Full theme record for a scored post: keys from the post text + the scorer's entity slug + coin name/ticker, plus the
    entity-account count and the category prior. Never raises."""
    try:
        slug = str(sc.get("theme") or "")
        th = assess(p.get("text") or "", p.get("handle") or p.get("author") or "",
                    extra=(slug, sc.get("name"), sc.get("ticker")))
        if not th:
            return {}
        th["supply30"] = supply30()
        th["entity"] = slug
        th["entity_accts"] = entity_accounts(slug, p.get("handle") or p.get("author") or "")
        th["category"] = sc.get("category")
        try:
            import wiki
            wiki.refresh_async()
            th["wiki"] = wiki.match(words(clean(p.get("text") or "")) | words(slug.replace("-", " ")) | words(sc.get("name") or "")
                                    | ({str(sc.get("ticker") or "").lower()} - STOP))
        except Exception:
            th["wiki"] = None
        th["cat_prior"] = category_prior(sc.get("category"))
        return th
    except Exception:
        log.exception("theme assess_scored failed")
        return {}
