"""Go-live preflight. READ-ONLY: sends nothing, changes nothing, prints no secrets.
Run:  .venv\\Scripts\\python preflight.py"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest"))
import config  # noqa: E402
import db  # noqa: E402
import gate  # noqa: E402
import sol  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
rows = []


def chk(ok, name, detail=""):
    rows.append((ok, name, detail))


async def claim_sim():
    """Build the creator-fee claim transaction and SIMULATE it (never sent). Proves the unrun claim path builds and signs."""
    kp = sol.wallet()
    try:
        raw = await sol.build_tx({"publicKey": str(kp.pubkey()), "action": "collectCreatorFee", "priorityFee": config.PRIORITY_FEE_SOL})
        tx = sol.sign(raw, kp)
        r = await sol.simulate(tx)
        err = (r.get("value") or {}).get("err")
        chk(True, "claim tx builds + signs + simulates", f"simulation: {'OK' if not err else err} (an error such as 'no fees to claim' is expected on a fresh wallet)")
    except Exception as e:
        chk(False, "claim tx builds + simulates", str(e)[:160])


async def pinata_test():
    """FREE but PUBLIC: uploads a 1x1 PNG and a tiny JSON to IPFS through the real launch code. Only with --pinata."""
    import base64
    import launch
    import aiohttp
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    try:
        async with aiohttp.ClientSession() as s:
            cid = await launch._pinata_upload(s, "preflight.png", png, "image/png")
        chk(True, "Pinata upload works (real, public)", f"cid {cid[:12]}...")
    except Exception as e:
        chk(False, "Pinata upload works", type(e).__name__ + ": " + str(e)[:100])


async def main():
    # main.py overrides .env when /live was used in Telegram (setting live_run=1, not killed): report the real state
    live = db.get_setting("live_run", "0") == "1" and db.get_setting("killed", "0") != "1"
    dry, mode = (False, "approve") if live else (config.DRY_RUN, config.MODE)
    src = " (from Telegram /live, overrides .env)" if live else " (.env)"
    chk(dry, "DRY_RUN is true (nothing is sent)", f"DRY_RUN={dry}{src}")
    chk(mode in ("shadow", "approve"), "MODE is shadow/approve (not auto)", f"{mode}{src}")
    chk(not os.path.exists(os.path.join(HERE, "STOP")), "no STOP file")
    chk(bool(config.PINATA_JWT), "IPFS (Pinata) key set")
    chk(bool(config.HELIUS_RPC_URL), "RPC url set")
    w = sol.wallet()
    chk(w is not None, "launch wallet loads")
    try:
        bal = await sol.balance_sol(force=True)
    except Exception as e:
        bal = None
        chk(False, "wallet balance readable", type(e).__name__)
    if bal is not None:
        per = config.create_cost() + config.DEV_BUY_SOL
        chk(bal >= 2 * per, f"wallet has >= 2 launches of SOL", f"{bal:.4f} SOL, ~{per:.4f}/launch -> {int(bal // per)} launches")
    chk(config.DAILY_SOL_BUDGET <= 0.05, "daily SOL budget <= 0.05", f"{config.DAILY_SOL_BUDGET}")
    chk(config.DEV_BUY_SOL <= 0.05, "dev buy <= 0.05", f"{config.DEV_BUY_SOL}")
    ls = gate.loss_stop_status()
    chk(True, "loss stop status", str(ls))
    wd = os.path.join(HERE, "watchdog.log")
    chk(os.path.exists(wd), "watchdog log present")
    c = db.conn()
    n_sc = c.execute("SELECT COUNT(*) FROM candidates WHERE json_extract(score,'$.score') >= ?", (config.min_score(),)).fetchone()[0]
    chk(n_sc > 0, f"posts ever scored >= live MIN_SCORE ({config.min_score()})", f"{n_sc}")
    try:
        import economics
        verdict = economics.go_no_go(config.DB_PATH)
    except Exception as e:
        verdict = f"GO / NOT YET: unknown ({type(e).__name__})"
    chk("GO" in verdict.split(":")[1][:4], "daily back-test rule", verdict)
    await claim_sim()
    if "--pinata" in sys.argv:
        await pinata_test()
    for ok, name, d in rows:
        print(("[ OK ] " if ok else "[FAIL] ") + name + (f"  -- {d}" if d else ""))
    bad = [r for r in rows if not r[0]]
    print("\nREADY to consider going live" if not bad else f"\n{len(bad)} item(s) not ready. Going live stays your call.")


if __name__ == "__main__":
    db.init() if hasattr(db, "init") else None
    asyncio.run(main())
