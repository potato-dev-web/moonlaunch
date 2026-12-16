"""Exit rules + creator-fee claims. Prices come from the PumpApi trade stream (no RPC price polling).

Rules (per position, entry = market cap right after our create/dev buy):
  - sell 50% at EXIT_FIRST_X  (2x), the rest at EXIT_SECOND_X (4x)
  - after EXIT_MAX_HOLD_MIN minutes: sell everything if volume in the last 15 min < EXIT_LOW_VOL_SOL
Creator fees: claimed hourly (pump.fun pays all of a creator's fees in one claim).
DRY_RUN=true: decisions are logged ('WOULD SELL') and positions marked, nothing is signed or sent.
dev_pnl_sol / fees are ESTIMATES derived from stream prices and wallet balance deltas, not exact accounting."""
import asyncio
import json
import logging
import time
from collections import defaultdict, deque

import config
import sweep
import db
import ingest_chain as chain
import sol

log = logging.getLogger("exit")
_vol_hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=200))   # mint -> (ts, cumulative volume)


def recent_volume(mint: str, window_s: int = 900) -> float | None:
    """SOL traded in the last window_s, or None if we have less history than that."""
    h = _vol_hist[mint]
    if not h or time.time() - h[0][0] < window_s:
        return None
    old = next((v for t, v in reversed(h) if time.time() - t >= window_s), h[0][1])
    return h[-1][1] - old


async def _sell(pos, pct: str, dry: bool) -> bool:
    mint = pos["mint"]
    if dry:
        log.warning("DRY_RUN WOULD SELL %s of %s", pct, mint[:8])
        return True
    kp = sol.wallet()
    body = {"publicKey": str(kp.pubkey()), "action": "sell", "mint": mint, "amount": pct,
            "denominatedInSol": "false", "slippage": config.SLIPPAGE_PCT, "priorityFee": config.PRIORITY_FEE_SOL,
            "pool": "pump"}
    sig = None
    try:
        raw = await sol.build_tx(body)
        stx = sol.sign(raw, kp)
        sig = await sol.send(stx)
        ok = await sol.confirm(sig, tx=stx)
    except Exception as e:
        log.error("sell failed: %s", str(e)[:200])
        ok = False
    db.conn().execute("INSERT INTO txs(kind,sig,sol,ok,ts) VALUES('sell',?,0,?,?)", (sig or "", int(ok), time.time()))
    return ok


_locks: dict[str, asyncio.Lock] = {}


def _lock(mint: str) -> asyncio.Lock:
    """One sell at a time per coin: a Telegram tap and the exit loop must not both sell the same tokens."""
    return _locks.setdefault(mint, asyncio.Lock())


def _left(pos) -> float:
    if pos["left_frac"] is not None:
        return pos["left_frac"]
    return 0.5 if pos["sold50"] else 1.0


def _apply_sale(c, pos, pct: int, ratio: float) -> bool:
    """Book a SUCCESSFUL sale of pct (50 or 100) of what is left. Returns True when the position is now closed."""
    left = _left(pos)
    f = left if pct >= 100 else left * 0.5
    new_left = max(left - f, 0.0)
    done = pct >= 100 or new_left < 0.05
    c.execute("UPDATE positions SET sold50=1, sold_all=?, left_frac=?, proceeds_est_sol=proceeds_est_sol+? WHERE mint=?",
              (int(done), 0.0 if done else new_left, pos["dev_buy_sol"] * ratio * f, pos["mint"]))
    if done:
        est = c.execute("SELECT proceeds_est_sol FROM positions WHERE mint=?", (pos["mint"],)).fetchone()[0]
        c.execute("UPDATE outcomes SET dev_pnl_sol=? WHERE mint=?", (est - pos["dev_buy_sol"], pos["mint"]))
    return done


async def manual_sell(mint: str, pct: int) -> str:
    """Sell 50% (of what is left) or 100% of OUR dev position in `mint`, on the user's Telegram tap (after a confirm tap).
    Uses the same sell path as the exit rules; under a dry-run position it only logs."""
    c = db.conn()
    if pct not in (50, 100):
        return "Only 50% or 100%."
    async with _lock(mint):
        pos = c.execute("SELECT * FROM positions WHERE mint=?", (mint,)).fetchone()
        if pos is None:
            return "Not one of our coins: nothing sold."
        if pos["sold_all"]:
            return "Already fully sold."
        dry = bool(pos["dry_run"])
        s = chain.stats.get(mint)
        ratio = (s["last"] / pos["entry_mcap_sol"]) if s and pos["entry_mcap_sol"] else 1.0
        ok = await _sell(pos, f"{pct}%", dry)
        if not ok:
            return f"Sell {pct}% FAILED (see main.log). Nothing changed; you can tap again."
        done = _apply_sale(c, pos, pct, ratio)
    log.warning("manual sell %d%% of %s (%s) via Telegram", pct, mint[:8], "dry" if dry else "real")
    return (f"{'DRY_RUN: would have sold' if dry else 'Sold'} {pct}% of what was left of the dev position ({ratio:.2f}x entry)."
            + ("" if done else " Some is still held and watched."))


async def check_positions():
    c = db.conn()
    for pos0 in c.execute("SELECT * FROM positions WHERE sold_all=0").fetchall():
        mint = pos0["mint"]
        async with _lock(mint):
            pos = c.execute("SELECT * FROM positions WHERE mint=?", (mint,)).fetchone()   # fresh: a tap may have sold it
            if pos is not None and not pos["sold_all"]:
                await _check_one(c, pos)


async def _check_one(c, pos):
    mint = pos["mint"]
    s = chain.stats.get(mint)
    dry = bool(pos["dry_run"])
    age_min = (time.time() - pos["created_ts"]) / 60
    if age_min >= config.EXIT_HARD_MAX_MIN:      # the stream forgets a coin at ~120 min: sell before we lose sight of it
        ratio = (s["last"] / pos["entry_mcap_sol"]) if s and pos["entry_mcap_sol"] else 1.0
        if await _sell(pos, "100%", dry):
            _apply_sale(c, pos, 100, ratio)
            log.warning("position %s closed at max age (%.0f min), %s", mint[:8], age_min, "dry" if dry else "real")
        return
    if not s:
        return
    _vol_hist[mint].append((time.time(), s["vol"]))
    mcap = s["last"]
    # entry mcap: the create event we stored (includes our dev buy); NOT the first 30 s poll, which snipers distort
    entry = pos["entry_mcap_sol"] or 0.0
    if not entry:
        row = c.execute("SELECT mcap0_sol FROM coins WHERE mint=?", (mint,)).fetchone()
        entry = (row["mcap0_sol"] if row and row["mcap0_sol"] else 0.0) or mcap
        if entry:
            c.execute("UPDATE positions SET entry_mcap_sol=? WHERE mint=?", (entry, mint))
    if not entry:
        return
    ratio = mcap / entry
    c.execute("UPDATE outcomes SET peak_mcap=?, volume_1h=? WHERE mint=?", (s["peak"], s["vol"], mint))

    if not pos["sold50"] and ratio >= config.EXIT_FIRST_X:
        if await _sell(pos, "50%", dry):
            _apply_sale(c, pos, 50, ratio)
            pos = c.execute("SELECT * FROM positions WHERE mint=?", (mint,)).fetchone()
    if ratio >= config.EXIT_SECOND_X or (age_min >= config.EXIT_MAX_HOLD_MIN and _low_volume(mint)):
        if await _sell(pos, "100%", dry):
            _apply_sale(c, pos, 100, ratio)
            est = c.execute("SELECT proceeds_est_sol FROM positions WHERE mint=?", (mint,)).fetchone()[0]
            log.warning("position %s closed (%s): ratio %.2fx, est pnl %+.4f SOL", mint[:8],
                        "dry" if dry else "real", ratio, est - pos["dev_buy_sol"])


def _low_volume(mint: str) -> bool:
    v = recent_volume(mint)
    return v is not None and v < config.EXIT_LOW_VOL_SOL


CREATOR_FEE_RATE = 0.003      # pump.fun bonding curve: 1.25% total fee, 0.30% to the creator (secondary source; verify)
CLAIM_COST_SOL = 0.000055     # priority fee + base fee of one claim tx
CLAIM_MIN_SOL = 10 * CLAIM_COST_SOL   # only claim when the estimate is worth >= 10 claims
_fee_vol: dict[str, float] = {}       # mint -> cumulative stream volume already counted
_accrued = {"sol": 0.0}
_fee_loaded = {"v": False}


def _load_fee_state():
    """The estimate used to live in memory only: after a restart, once the coins aged out of the stats window it stayed 0."""
    if _fee_loaded["v"]:
        return
    _fee_loaded["v"] = True
    try:
        j = json.loads(db.get_setting("fee_state", "") or "{}")
        _accrued["sol"] = float(j.get("accrued", 0.0))
        _fee_vol.update({k: float(v) for k, v in (j.get("vol") or {}).items()})
    except Exception as e:
        log.warning("fee state not loaded: %s", str(e)[:100])


def _save_fee_state():
    db.set_setting("fee_state", json.dumps({"accrued": _accrued["sol"], "vol": _fee_vol}))


def _accrue_fees(c):
    """Estimate unclaimed creator fees from stream volume on our real launches (no RPC)."""
    _load_fee_state()
    changed = False
    for (mint,) in c.execute("SELECT mint FROM launches WHERE dry_run=0 AND COALESCE(status,'ok')!='failed'").fetchall():
        s = chain.stats.get(mint)
        if not s:
            continue
        prev = _fee_vol.get(mint, 0.0)
        if s["vol"] > prev:
            _accrued["sol"] += (s["vol"] - prev) * CREATOR_FEE_RATE
            _fee_vol[mint] = s["vol"]
            changed = True
    if changed:
        _save_fee_state()


async def claim_fees():
    """Creator-fee claim: only when the estimated unclaimed fee covers >= 10 claim txs, at most hourly.
    Also once a day while any real launch is younger than 7 days (the stream drops coins after STATS_KEEP_MINUTES,
    so after a restart the estimate can read 0 while fees are still on chain)."""
    c = db.conn()
    last = c.execute("SELECT mint FROM launches WHERE dry_run=0 AND COALESCE(status,'ok')='ok' ORDER BY ts DESC LIMIT 1").fetchone()
    if not last:
        return
    _accrue_fees(c)
    since = time.time() - float(db.get_setting("last_claim_ts", "0"))   # persisted: a restart can't re-trigger it
    recent = c.execute("SELECT 1 FROM launches WHERE dry_run=0 AND COALESCE(status,'ok')='ok' AND ts>? LIMIT 1",
                       (time.time() - 7 * 86400,)).fetchone()
    due = ((_accrued["sol"] >= CLAIM_MIN_SOL and since >= 3600) or (_accrued["sol"] > CLAIM_COST_SOL and since >= 86400)
           or (recent is not None and since >= 86400))
    if not due:
        return
    db.set_setting("last_claim_ts", time.time())
    kp = sol.wallet()
    try:
        before = await sol.balance_sol(force=True)
        raw = await sol.build_tx({"publicKey": str(kp.pubkey()), "action": "collectCreatorFee",
                                  "priorityFee": config.PRIORITY_FEE_SOL})
        ctx = sol.sign(raw, kp)
        sig = await sol.send(ctx)
        ok = await sol.confirm(sig, tx=ctx)
        after = await sol.balance_sol(force=True)
    except Exception as e:
        log.warning("fee claim failed: %s", str(e)[:160])
        return
    gained = max(after - before, 0.0)
    c.execute("INSERT INTO txs(kind,sig,sol,ok,ts) VALUES('claim',?,?,?,?)", (sig, gained, int(ok), time.time()))
    if ok and gained > 0:   # attributed to the latest launch (pump.fun pays all creator fees at once): an approximation
        c.execute("UPDATE outcomes SET fees_earned_sol=fees_earned_sol+? WHERE mint=?", (gained, last["mint"]))
    log.info("creator fee claim: ok=%s, +%.6f SOL (estimate was %.6f)", ok, gained, _accrued["sol"])
    if ok:
        _accrued["sol"] = 0.0
        _save_fee_state()


async def run():
    while True:
        try:
            import launch
            await launch.reconcile_pending()
            await check_positions()
            await claim_fees()
            await sweep.sweep_once()
        except Exception:
            log.exception("exit loop failed")
        await asyncio.sleep(30)
