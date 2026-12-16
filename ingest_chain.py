"""Chain data.

Primary: PumpApi free firehose (wss://stream.pumpapi.io, no key, 1 connection per IP, ~0.7 MB/s).
  pump.fun creates -> `coins`; every pump.fun buy/sell on a coin we saw created -> in-memory aggregates
  -> flushed to `coin_stats` (peak mcap, volume, first-5/15-min volume, buyers, dev buys/sells).
Fallback: PumpPortal free new-token stream (creates only, free). Inserts are deduped by mint.
Nothing here spends money. Only public data is read; nothing is sent.
"""
import asyncio
import json
import logging
import random
import time

import websockets

import config
import db

log = logging.getLogger("chain")
PUMPAPI_URL = "wss://stream.pumpapi.io/"
PORTAL_URL = "wss://pumpportal.fun/api/data"

stats: dict[str, dict] = {}   # mint -> live aggregates (pump.fun coins created since we started)
_dirty: set[str] = set()
bw = {"bytes": 0, "msgs": 0, "t0": time.time(), "last_msg": 0.0}   # bandwidth meter / liveness


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


MAX_TRADE_SOL = 100.0   # one trade on the pump.fun bonding curve can't move more than ~85 SOL
bad_units = {"lamports": 0, "dropped": 0}


def _sol_amount(x) -> float:
    """quoteAmount in SOL. The stream occasionally reports it in lamports (1e-9 SOL): 0.0082 SOL arrived as 8193818,
    which inflated 240 coins' volume to millions of SOL (seen 15 Dec). Convert those; drop anything still impossible."""
    v = _f(x)
    if v > MAX_TRADE_SOL:
        v /= 1e9
        if v > MAX_TRADE_SOL:
            bad_units["dropped"] += 1
            return 0.0
        bad_units["lamports"] += 1
    return max(v, 0.0)


def _new_stats(mint, creator, t0=None):
    if mint not in stats:
        stats[mint] = {"creator": creator, "t0": t0 or time.time(), "events": 0, "buys": 0, "sells": 0,
                       "buyers": set(), "vol": 0.0, "vol5": 0.0, "vol15": 0.0, "peak": 0.0, "last": 0.0,
                       "dev_bought": 0.0, "dev_sold": 0.0, "dev_sold_sol": 0.0}


def dev_sold_frac(s) -> float:
    return s["dev_sold"] / s["dev_bought"] if s["dev_bought"] > 0 else 0.0


def _on_create(d: dict):
    mint = d.get("mint")
    if not mint:
        return
    creator = d.get("txSigner")
    sol = _sol_amount(d.get("quoteAmount"))
    db.add_coin(mint, d.get("name"), d.get("symbol"), creator, sol, _f(d.get("marketCapSol")), d.get("uri"))
    _new_stats(mint, creator)
    s = stats[mint]
    s["dev_bought"] += _f(d.get("initialBuy"))
    s["last"] = s["peak"] = _f(d.get("marketCapSol"))


def _on_trade(d: dict):
    s = stats.get(d.get("mint"))
    if s is None:
        return
    now = time.time()
    age = now - s["t0"]
    sol = _sol_amount(d.get("quoteAmount"))
    tok = _f(d.get("tokenAmount"))
    mcap = _f(d.get("marketCapSol"))
    who = d.get("txSigner")
    s["events"] += 1
    s["vol"] += sol
    if age <= 300:
        s["vol5"] += sol
    if age <= 900:
        s["vol15"] += sol
    if mcap:
        s["last"] = mcap
        s["peak"] = max(s["peak"], mcap)
    if d.get("action") == "buy":
        s["buys"] += 1
        s["buyers"].add(who)
        if who == s["creator"]:
            s["dev_bought"] += tok
    else:
        s["sells"] += 1
        if who == s["creator"]:
            s["dev_sold"] += tok
            s["dev_sold_sol"] += sol
    _dirty.add(d["mint"])


def flush():
    rows = []
    for m in list(_dirty):
        s = stats.get(m)
        if s:
            rows.append((m, s["events"], s["buys"], s["sells"], len(s["buyers"]), s["vol"], s["vol5"], s["vol15"],
                         s["peak"], s["last"], s["dev_bought"], s["dev_sold"], s["dev_sold_sol"], time.time()))
    _dirty.clear()
    if rows:
        db.conn().executemany(
            "INSERT OR REPLACE INTO coin_stats(mint,events,buys,sells,buyers,vol_sol,vol_sol_first5,vol_sol_first15,"
            "peak_mcap_sol,last_mcap_sol,dev_bought_tokens,dev_sold_tokens,dev_sold_sol,updated) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


async def _housekeeping():
    last_bw = (time.time(), 0)
    while True:
        await asyncio.sleep(30)
        flush()
        now = time.time()
        for m in [m for m, s in stats.items() if now - s["t0"] > config.STATS_KEEP_MINUTES * 60]:
            _dirty.add(m); flush(); stats.pop(m, None)
        if now - last_bw[0] >= 600:  # every 10 min: bandwidth + liveness report
            mb = (bw["bytes"] - last_bw[1]) / 1e6
            db.usage_add("stream_mb", int(mb))
            log.info("pumpapi stream: %.0f msgs/s, %.2f MB/s (~%.0f GB/day) | tracking %d coins | today %d MB | "
                     "lamport amounts fixed %d, impossible dropped %d",
                     bw["msgs"] / max(now - bw["t0"], 1), mb / (now - last_bw[0]), mb / (now - last_bw[0]) * 86.4,
                     len(stats), db.usage_get("stream_mb"), bad_units["lamports"], bad_units["dropped"])
            last_bw = (now, bw["bytes"])


async def _pumpapi_loop():
    backoff = 2
    while True:
        try:
            async with websockets.connect(PUMPAPI_URL, open_timeout=15, ping_interval=20, ping_timeout=30,
                                          max_size=None) as ws:
                log.info("connected to PumpApi stream")
                backoff = 2
                async for raw in ws:
                    bw["bytes"] += len(raw); bw["msgs"] += 1; bw["last_msg"] = time.time()
                    d = json.loads(raw)
                    a = d.get("action")
                    if a not in ("create", "buy", "sell") or d.get("pool") != "pump":
                        continue
                    _on_create(d) if a == "create" else _on_trade(d)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("pumpapi stream dropped (%s); retry in %ss", type(e).__name__, backoff)
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 60)


async def _portal_loop():
    """Free PumpPortal creates: fallback source for race counts if PumpApi is down."""
    backoff = 2
    while True:
        try:
            async with websockets.connect(PORTAL_URL, open_timeout=15, ping_interval=20, ping_timeout=20) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                backoff = 2
                async for raw in ws:
                    d = json.loads(raw)
                    if d.get("txType") == "create" and d.get("mint"):
                        db.add_coin(d["mint"], d.get("name"), d.get("symbol"), d.get("traderPublicKey"),
                                    _f(d.get("solAmount")), _f(d.get("marketCapSol")), d.get("uri"))
                        if config.PUMPAPI_LIVE:  # so trades are counted even if PumpApi missed the create
                            _new_stats(d["mint"], d.get("traderPublicKey"))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("portal stream dropped (%s); retry in %ss", type(e).__name__, backoff)
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 60)


def restore_stats() -> int:
    """After a restart, keep tracking coins still inside the STATS_KEEP window. Without this every restart froze
    those coins' volume at the last flush (the back-test then saw them as dead). Distinct buyers are restored
    as a count (placeholder ids), so new buyers still add on top."""
    since = time.time() - config.STATS_KEEP_MINUTES * 60
    rows = db.conn().execute(
        "SELECT k.mint, k.creator, k.ts, k.mcap0_sol, s.* FROM coins k LEFT JOIN coin_stats s USING(mint) "
        "WHERE k.ts >= ?", (since,)).fetchall()
    for r in rows:
        _new_stats(r["mint"], r["creator"], t0=r["ts"])
        s = stats[r["mint"]]
        if r["events"] is not None:
            s.update(events=r["events"], buys=r["buys"], sells=r["sells"], vol=r["vol_sol"], vol5=r["vol_sol_first5"],
                     vol15=r["vol_sol_first15"], peak=r["peak_mcap_sol"], last=r["last_mcap_sol"],
                     dev_bought=r["dev_bought_tokens"], dev_sold=r["dev_sold_tokens"], dev_sold_sol=r["dev_sold_sol"])
            s["buyers"] = {f"_restored{i}" for i in range(r["buyers"] or 0)}
        else:
            s["last"] = s["peak"] = r["mcap0_sol"] or 0.0
    return len(rows)


async def run():
    n = restore_stats()
    if n:
        log.info("restored live stats for %d coins created in the last %d min", n, config.STATS_KEEP_MINUTES)
    tasks = [asyncio.create_task(_housekeeping()), asyncio.create_task(_portal_loop())]
    if config.PUMPAPI_LIVE:
        tasks.append(asyncio.create_task(_pumpapi_loop()))
    else:
        log.info("PUMPAPI_LIVE=false: no trade data (PumpPortal free creates only)")
    async def prune():
        while True:
            db.prune_coins(); await asyncio.sleep(3600)
    tasks.append(asyncio.create_task(prune()))
    await asyncio.gather(*tasks)
