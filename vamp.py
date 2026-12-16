"""Vamp lane: an existing pump.fun coin that got real volume early but whose dev dumped (or that collapsed).
The meme may be good while the first coin is ruined -> candidate for a better re-launch.
Emits source='vamp' candidates into the same pipeline (filter -> triage -> score -> race -> gate).
Thresholds are first guesses (config VAMP_*): calibrate from data; shadow mode only."""
import asyncio
import logging
import time

import config
import db
import ingest_chain as chain

log = logging.getLogger("vamp")


async def run(q: asyncio.Queue):
    emitted: set[str] = set()
    while True:
        await asyncio.sleep(60)
        now = time.time()
        for mint, s in list(chain.stats.items()):
            age = now - s["t0"]
            if mint in emitted or age < 300 or age > 1800:      # look 5-30 min after creation
                continue
            if s["vol15"] < config.VAMP_MIN_VOL_SOL:
                continue
            if len(s["buyers"]) < config.VAMP_MIN_BUYERS:      # wash-traded / single-whale volume is not demand
                continue
            frac = chain.dev_sold_frac(s)
            died = s["peak"] > 0 and s["last"] < 0.3 * s["peak"]
            if not (frac > config.VAMP_DEV_SOLD_FRAC or died):
                continue
            emitted.add(mint)
            coin = db.conn().execute("SELECT name, symbol, uri FROM coins WHERE mint=?", (mint,)).fetchone()
            if not coin:
                continue
            why = f"dev sold {frac*100:.0f}% of their tokens" if frac > config.VAMP_DEV_SOLD_FRAC else "price collapsed"
            text = (f"Existing pump.fun coin '{coin['name']}' (${coin['symbol']}): {s['vol15']:.0f} SOL traded in its "
                    f"first 15 min by {len(s['buyers'])} buyers, peak mcap {s['peak']:.0f} SOL, now {s['last']:.0f} SOL; "
                    f"{why}. This is a coin, not a post: judge whether the underlying MEME (name/ticker) deserves a "
                    f"better, differently-named re-launch.")
            p = {"id": mint, "url": f"https://pump.fun/coin/{mint}", "handle": "", "author": coin["name"],
                 "followers": 0, "kind": "vamp", "source": "vamp", "text": text, "media": [], "has_video": False,
                 "quoted_handle": None, "vamp": {"vol15": s["vol15"], "peak": s["peak"], "last": s["last"],
                                                 "dev_sold_frac": frac, "buyers": len(s["buyers"])}}
            cid = db.add_candidate("vamp", mint, p, text, coin["name"], 0)
            if cid is None:
                continue
            p["_cid"] = cid
            log.info("VAMP candidate #%s %s (%s) vol15=%.0f SOL, %s", cid, coin["symbol"], mint[:6], s["vol15"], why)
            await q.put(p)
