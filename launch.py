"""Launch a coin on pump.fun: art -> IPFS metadata -> create + dev buy (one wallet, signed locally).

DRY_RUN=true  : art + a REAL unsigned tx from PumpPortal, signed locally and SIMULATED on the RPC. Never sent.
DRY_RUN=false : uploads to IPFS (Pinata), sends the tx, confirms, records everything.
Rules: single wallet, one dev buy, no bundling, no multi-wallet buys, no wash trading, no fake socials,
no claim that the source author endorses the coin. Creator fees accrue to the launch wallet."""
import asyncio
import json
import re
import logging
import time

import aiohttp
from solders.keypair import Keypair

import art
import config
import db
import sol

log = logging.getLogger("launch")
LOCK = asyncio.Lock()      # approval -> send -> record runs one launch at a time (main.py holds it)
DRY_URI = "https://ipfs.io/ipfs/DRYRUN-placeholder"


async def _announce(sc, mint, sig, dry, dev=None):
    try:
        import tg_bot                                   # local import: tg_bot imports launch
        await tg_bot.launched(sc, mint, sig, dry, dev)
    except Exception as e:
        log.warning("launch announce failed: %s", str(e)[:160])


def description(sc: dict, p: dict) -> str:
    base = str(sc.get("description") or sc.get("name") or "").strip()[:160]
    # the source post link goes in the metadata "website" field (see _metadata_uri), not in the blurb
    return f"{base}\n\nCommunity coin, not affiliated with the source author."[:300]


async def _pinata_upload(session: aiohttp.ClientSession, name: str, data: bytes, ctype: str) -> str:
    for attempt in range(2):
        try:
            form = aiohttp.FormData()
            form.add_field("network", "public")
            form.add_field("file", data, filename=name, content_type=ctype)
            async with session.post("https://uploads.pinata.cloud/v3/files", data=form,
                                    headers={"Authorization": f"Bearer {config.PINATA_JWT}"},
                                    timeout=aiohttp.ClientTimeout(total=30)) as r:
                j = await r.json()
                if r.status == 200 and j.get("data", {}).get("cid"):
                    return j["data"]["cid"]
                raise RuntimeError(f"pinata {r.status}")
        except Exception as e:
            log.warning("pinata upload failed (try %d): %s", attempt + 1, type(e).__name__)
    raise RuntimeError("ipfs upload failed")


def source_link(p: dict) -> str | None:
    """The source post URL, if it is a plain X/Twitter status link."""
    u = str(p.get("url") or "").split("?")[0]
    return u if re.match(r"^https://(x|twitter)\.com/[A-Za-z0-9_]{1,15}/status/\d+$", u) else None


async def _metadata_uri(sc: dict, p: dict, png_path: str) -> str:
    async with aiohttp.ClientSession() as s:
        with open(png_path, "rb") as f:
            img_cid = await _pinata_upload(s, "coin.png", f.read(), "image/png")
        meta = {"name": sc["name"], "symbol": sc["ticker"], "image": f"https://ipfs.io/ipfs/{img_cid}",
                "description": description(sc, p)}
        # Provenance only: the post that inspired the coin goes in "website". Never "twitter"/"telegram" (those
        # would pose as the coin's own socials, and we have none).
        src = source_link(p)
        if src:
            meta["website"] = src
        meta_cid = await _pinata_upload(s, "metadata.json", json.dumps(meta).encode(), "application/json")
    return f"https://ipfs.io/ipfs/{meta_cid}"


def meta_flags(sc: dict, p: dict) -> dict:
    """What went into the coin's metadata, logged per launch so a later analysis can use our own data
    (the 16 Dec back-test could only look at other creators' coins)."""
    try:   # called right after a real send: never let logging break recording the launch
        n = db.conn().execute("SELECT COUNT(*) FROM launches WHERE dry_run=0").fetchone()[0]
        return {"src_link": int(source_link(p) is not None), "desc_len": len(description(sc, p)), "wallet_launches": n}
    except Exception as e:
        log.warning("meta_flags failed: %s", str(e)[:100])
        return {}


_uri_tasks: dict[int, "asyncio.Task"] = {}   # candidate id -> metadata upload started while the approval card is open


def prefetch_uri(cid: int, sc: dict, p: dict, png_path: str | None):
    """Start the IPFS upload while the approval card is open, so tapping Approve does not wait for it.
    (A rejected card leaves one small image + json on public IPFS: the price of the saved seconds.)"""
    if config.DRY_RUN or not png_path or not config.PINATA_JWT or cid in _uri_tasks:
        return
    t = asyncio.create_task(_metadata_uri(sc, p, png_path))
    _uri_tasks[cid] = t
    t.add_done_callback(lambda f: (not f.cancelled()) and f.exception())


def drop_uri(cid: int):
    t = _uri_tasks.pop(cid, None)
    if t is not None and not t.done():
        t.cancel()


async def _get_uri(cid: int, sc: dict, p: dict, png: str) -> str:
    t = _uri_tasks.pop(cid, None)
    if t is not None:
        try:
            return await asyncio.wait_for(asyncio.shield(t), 60)
        except Exception as e:
            log.warning("prefetched upload unusable (%s): uploading again", type(e).__name__)
    return await _metadata_uri(sc, p, png)


def _insert_launch(cid, mint, sc, sigs, dry, flags, dev, status="ok"):
    f = flags or {}
    db.conn().execute(
        "INSERT INTO launches(candidate_id,mint,name,ticker,dev_buy_sol,tx_sigs,dry_run,ts,src_link,desc_len,wallet_launches,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, mint, sc["name"], sc["ticker"], dev, json.dumps(sigs), int(dry), time.time(),
         f.get("src_link"), f.get("desc_len"), f.get("wallet_launches"), status))


def _set_status(mint: str, status: str):
    db.conn().execute("UPDATE launches SET status=? WHERE mint=? AND dry_run=0", (status, mint))


def _open_position(cid, mint, dry, entry_mcap, dev, created_ts=None):
    """The coin exists: outcome row, A/B counter, and (only with a dev buy) a position the exit rules watch."""
    c = db.conn()
    c.execute("INSERT OR IGNORE INTO outcomes(mint) VALUES(?)", (mint,))
    config.advance_alternation()      # A/B test: the next launch uses the other arm (only counts launches that exist)
    if dev <= 0:       # no dev buy = no tokens to watch or sell; creator fees are still claimed (launches table)
        return
    c.execute("INSERT OR REPLACE INTO positions(mint,candidate_id,dev_buy_sol,entry_mcap_sol,created_ts,dry_run) "
              "VALUES(?,?,?,?,?,?)", (mint, cid, dev, entry_mcap, created_ts or time.time(), int(dry)))


def _record(cid, mint, sc, sigs, dry, entry_mcap, flags=None, dev=None):
    dev = config.DEV_BUY_SOL if dev is None else dev
    _insert_launch(cid, mint, sc, sigs, dry, flags, dev)
    _open_position(cid, mint, dry, entry_mcap, dev)


async def _alert(msg: str):
    try:
        import tg_bot
        await tg_bot.alert(msg)
    except Exception as e:
        log.warning("alert failed: %s", str(e)[:120])


async def run(p: dict, sc: dict, rc: dict, cid: int, photo_path: str | None = None) -> str:
    """Returns the decision string for the candidate row. The dev buy is the one the approval card showed (p['_dev'])."""
    dry = config.DRY_RUN
    dev = p["_dev"] if p.get("_dev") is not None else config.next_dev_buy()
    # ---- hard guards ----
    if dev < 0 or dev > config.SAFETY_MAX_DEV_BUY_SOL:   # 0 = launch without a dev buy
        return f"error:launch(dev buy {dev} outside 0..{config.SAFETY_MAX_DEV_BUY_SOL} safety cap)"
    kp = sol.wallet()
    if kp is None:
        return "error:launch(no valid WALLET_PRIVATE_KEY)"
    if not sc.get("name") or not sc.get("ticker"):
        return "error:launch(missing name/ticker)"
    if not dry:
        if not config.PINATA_JWT:
            return "error:launch(PINATA_JWT missing)"
        bal = await sol.balance_sol(force=True)          # fresh: the cached one can be a minute old
        margin = config.LAUNCH_MARGIN_SOL if dev > 0 else config.LAUNCH_MARGIN_NO_DEV_SOL
        if bal < dev + margin:   # dev buy + rent/fees margin
            return f"error:launch(wallet balance {bal:.4f} SOL too low)"

    png = photo_path or art.coin_image(sc)
    uri = DRY_URI if dry else await _get_uri(cid, sc, p, png)
    mint_kp = Keypair()
    mint = str(mint_kp.pubkey())
    body = {"publicKey": str(kp.pubkey()), "action": "create",
            "tokenMetadata": {"name": sc["name"][:32], "symbol": sc["ticker"][:10], "uri": uri},
            "mint": mint, "denominatedInSol": "true", "amount": dev,
            "slippage": config.SLIPPAGE_PCT, "priorityFee": config.PRIORITY_FEE_SOL, "pool": "pump"}
    # PumpPortal wants nested JSON for tokenMetadata: send as JSON, not form data
    raw = await _build_create(body)
    tx = sol.sign(raw, mint_kp, kp)

    if dry:
        info = {"tx_bytes": len(bytes(tx)), "mint": mint[:8] + "..", "uri": "placeholder"}
        try:
            sim = await sol.simulate(tx)
            err = (sim.get("value") or {}).get("err")
            info["simulation"] = "OK" if not err else f"would fail: {err}"
        except Exception as e:
            info["simulation"] = f"not run ({str(e)[:80]})"
        log.warning("DRY_RUN launch %s ($%s) dev buy %s SOL: %s", sc["name"], sc["ticker"], dev, info)
        _record(cid, mint, sc, [], True, 0.0, meta_flags(sc, p), dev)
        await _announce(sc, mint, None, True, dev)
        return "launched:dry-run"

    # ---------------- REAL SEND ----------------
    # The launch row is written BEFORE sending, with the signature known locally: a crash, a restart or a lost reply
    # can no longer leave a live coin that the caps, loss stop and exit rules know nothing about.
    sig = str(tx.signatures[0])
    _insert_launch(cid, mint, sc, [sig], False, meta_flags(sc, p), dev, "pending")
    rejected = False
    try:
        await sol.send(tx)
    except Exception as e:
        log.error("launch send failed: %s", str(e)[:200])
        rejected = isinstance(e, RuntimeError) and str(e).startswith("rpc ")   # the node answered with an error: nothing landed
        sent = False
    else:
        sent = True
    state = "failed" if rejected else await sol.confirm_state(sig, mint, timeout=60 if sent else 20, rebroadcast=tx)
    if state != "unknown":
        db.conn().execute("INSERT INTO txs(kind,sig,sol,ok,ts) VALUES('create',?,?,?,?)", (sig, dev, int(state == "ok"), time.time()))
    if state == "failed":
        _set_status(mint, "failed")
        return f"error:launch(tx failed, sig={sig[:10]})"
    if state == "unknown":
        _set_status(mint, "unknown")     # still counts toward the caps; reconcile_pending() settles it
        await _alert(f"Launch of {sc['name']} not confirmed after the wait: it may still land. Mint {mint}. "
                     f"It is counted in the caps and re-checked automatically.")
        return f"error:launch(unconfirmed, sig={sig[:10]}; re-checking)"
    _set_status(mint, "ok")
    _open_position(cid, mint, False, 0.0, dev)      # entry mcap comes from the stored create event (exit.py)
    sol._bal["t"] = 0  # force a fresh balance next time
    log.warning("LAUNCHED %s ($%s) mint=%s sig=%s", sc["name"], sc["ticker"], mint, sig)
    await _announce(sc, mint, sig, False, dev)
    return f"launched:{mint[:8]}"


async def reconcile_pending() -> int:
    """Settle launches that were sent but never confirmed (restart mid-launch, slow confirm, lost reply).
    Rows younger than 2 min are skipped (they may still be inside launch.run). Returns how many were settled."""
    c = db.conn()
    rows = c.execute("SELECT * FROM launches WHERE dry_run=0 AND status IN ('pending','unknown') AND ts < ?",
                     (time.time() - 120,)).fetchall()
    n = 0
    for r in rows:
        try:
            sigs = json.loads(r["tx_sigs"] or "[]")
            state = await sol.confirm_state(sigs[0], r["mint"], timeout=0) if sigs else "unknown"
        except Exception as e:
            log.warning("reconcile %s failed: %s", (r["mint"] or "")[:8], str(e)[:100])
            continue
        if state == "unknown" and time.time() - r["ts"] > 600:
            state = "failed"           # neither on chain nor a coin after 10 min: the transaction expired unsent
        if state == "unknown":
            continue
        _set_status(r["mint"], state)
        c.execute("INSERT INTO txs(kind,sig,sol,ok,ts) VALUES('create',?,?,?,?)",
                  (sigs[0] if sigs else "", r["dev_buy_sol"], int(state == "ok"), time.time()))
        if state == "ok":
            _open_position(r["candidate_id"], r["mint"], False, 0.0, r["dev_buy_sol"] or 0.0, created_ts=r["ts"])
            await _alert(f"Recovered an unconfirmed launch: {r['name']} (${r['ticker']}) is live. Mint {r['mint']}. "
                         f"{'Sell buttons: /positions.' if (r['dev_buy_sol'] or 0) > 0 else 'No dev buy, so nothing to sell.'}")
        log.warning("reconciled launch %s: %s", (r["mint"] or "")[:8], state)
        n += 1
    return n


async def _build_create(body: dict) -> bytes:
    """trade-local 'create' needs tokenMetadata as a JSON object, so this one call posts JSON."""
    async with aiohttp.ClientSession() as s:
        for attempt in range(2):
            try:
                async with s.post(sol.LOCAL_API, json=body, timeout=aiohttp.ClientTimeout(total=20)) as r:
                    content = await r.read()
                    if r.status == 200:
                        return content
                    raise RuntimeError(f"pumpportal {r.status}: {content[:200]!r}")
            except Exception as e:
                if attempt == 1:
                    raise
                log.warning("build create failed (try 1): %s", str(e)[:120])
    raise RuntimeError("unreachable")
