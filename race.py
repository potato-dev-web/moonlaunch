"""Race check: how many coins already launched on this narrative in the last 10 min, and whether one of them
is already running (real volume from many buyers) in the last 60 min."""
import re
import time

import db

STOP = {"coin", "token", "pump", "meme", "solana", "official", "the", "and", "for", "with", "memecoin", "fun"}
WINDOW_S = 600
RUNNER_WINDOW_S = 3600
# Back-test (PumpApi replay 2026-12-13 18-20 UTC, dev buy <= 0.1 SOL): copies launched after a runner already
# existed reached organic volume 2.7% of the time (first copies: 6.0%) and earned ~1/5 of the creator fees.
RUNNER_MIN_VOL_SOL = 20
RUNNER_MIN_BUYERS = 20


def keywords(sc: dict) -> list[str]:
    words = re.findall(r"[A-Za-z0-9]+", f"{sc.get('name', '')} {sc.get('ticker', '')}")
    return [w for w in {w.lower() for w in words} if len(w) >= 4 and w not in STOP]


def count(sc: dict, since: float | None = None, until: float | None = None):
    since = since if since is not None else time.time() - WINDOW_S
    return db.match_coins(sc.get("name"), sc.get("ticker"), keywords(sc), since, until)


def runner(sc: dict):
    """A matching coin from the last hour with real volume from many buyers (from the PumpApi stream), or None."""
    for r in count(sc, since=time.time() - RUNNER_WINDOW_S):
        st = db.conn().execute("SELECT vol_sol, buyers FROM coin_stats WHERE mint=?", (r["mint"],)).fetchone()
        if st and st["vol_sol"] >= RUNNER_MIN_VOL_SOL and st["buyers"] >= RUNNER_MIN_BUYERS:
            return {"symbol": r["symbol"], "vol_sol": round(st["vol_sol"], 1), "buyers": st["buyers"]}
    return None


def check(sc: dict) -> dict:
    """0-3 go; 4-15 only if score >= 85; 15+ skip; any copy already running -> skip (we would be a late copy)."""
    rows = count(sc)
    n = len(rows)
    run = runner(sc)
    if run:
        ok, why = False, f"runner exists: {run['symbol']} {run['vol_sol']} SOL/{run['buyers']} buyers"
    elif n <= 3:
        ok, why = True, "clear"
    elif n <= 15:
        ok, why = sc.get("score", 0) >= 85, "crowded: needs score>=85"
    else:
        ok, why = False, "saturated"
    return {"count": n, "ok": ok, "why": why, "runner": run,
            "examples": [f"{r['symbol']}:{r['name']}" for r in rows[:5]]}


def strict(sc: dict, since: float):
    """For pasted links: only coins that are really the SAME thing. Same ticker, same name, or 2+ shared distinctive words.
    One shared generic word ("christmas", "winter") is a theme, not a copy. Returns (rows, running_copy_or_None)."""
    n, t = db.norm(sc.get("name")), db.norm(sc.get("ticker"))
    kws = [db.norm(k) for k in keywords(sc) if len(db.norm(k)) >= 4]
    rows = []
    for r in count(sc, since=since):
        same = (t and (r["sym_norm"] or "") == t) or (n and (r["name_norm"] or "") == n)
        shared = sum(1 for k in kws if k in (r["name_norm"] or "") or k in (r["sym_norm"] or ""))
        if same or shared >= 2:
            rows.append(r)
    run = None
    for r in rows:
        st = db.conn().execute("SELECT vol_sol, buyers FROM coin_stats WHERE mint=?", (r["mint"],)).fetchone()
        if st and st["vol_sol"] >= RUNNER_MIN_VOL_SOL and st["buyers"] >= RUNNER_MIN_BUYERS:
            run = {"symbol": r["symbol"], "vol_sol": round(st["vol_sol"], 1), "buyers": st["buyers"]}
            break
    return rows, run
