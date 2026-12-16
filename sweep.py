"""Profit sweep: once a day, move the hot wallet's SOL above SWEEP_FLOOR_SOL to the user's own wallet (SWEEP_TO).
Why: the launch wallet's key sits in .env on this PC; profits shouldn't pile up there.
Safety:
  - OFF unless SWEEP_ENABLED=true in .env (the user turns it on, not the code).
  - DRY_RUN=true -> the transfer is built, signed and SIMULATED only; nothing is sent.
  - Sends only to SWEEP_TO, which must be a valid address and not the hot wallet itself.
  - Skips tiny sweeps (< SWEEP_MIN_SOL) and never takes the wallet below the floor.
Every sweep (or simulated one) is recorded in txs (kind 'sweep') and reported on Telegram."""
import logging
import time

from solders.message import MessageV0
from solders.hash import Hash
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

import config
import db
import sol
import tg_bot

log = logging.getLogger("sweep")
FEE_SOL = 0.000005          # base fee of one transfer (no priority fee needed)
LAMPORTS = 1_000_000_000


def destination() -> Pubkey | None:
    try:
        to = Pubkey.from_string((config.SWEEP_TO or "").strip())
    except Exception:
        return None
    kp = sol.wallet()
    if kp is None or to == kp.pubkey():
        return None             # sweeping into the hot wallet itself would do nothing
    return to


async def _build(amount_sol: float, to: Pubkey) -> VersionedTransaction:
    kp = sol.wallet()
    bh = await sol.rpc("getLatestBlockhash", [{"commitment": "confirmed"}])
    ix = transfer(TransferParams(from_pubkey=kp.pubkey(), to_pubkey=to, lamports=int(amount_sol * LAMPORTS)))
    msg = MessageV0.try_compile(kp.pubkey(), [ix], [], Hash.from_string(bh["value"]["blockhash"]))
    return VersionedTransaction(msg, [kp])


async def sweep_once(force: bool = False) -> str:
    """One sweep check. Returns what happened (also logged). force=True ignores the once-a-day timer."""
    if not config.SWEEP_ENABLED:
        return "off"
    to = destination()
    if to is None:
        return "error: SWEEP_TO missing, invalid, or equal to the hot wallet"
    if not force and time.time() - float(db.get_setting("last_sweep_ts", "0")) < 86400:
        return "not due"
    db.set_setting("last_sweep_ts", time.time())
    bal = await sol.balance_sol(force=True)
    amount = round(bal - config.SWEEP_FLOOR_SOL - FEE_SOL, 9)
    if amount < config.SWEEP_MIN_SOL:
        return f"nothing to sweep: balance {bal:.4f} SOL, floor {config.SWEEP_FLOOR_SOL}"
    tx = await _build(amount, to)
    short = f"{str(to)[:4]}..{str(to)[-4:]}"
    if config.DRY_RUN:
        sim = await sol.simulate(tx)
        err = (sim.get("value") or {}).get("err")
        res = f"DRY_RUN: would sweep {amount:.4f} SOL to {short} (simulation {'OK' if not err else err})"
        db.conn().execute("INSERT INTO txs(kind,sig,sol,ok,ts) VALUES('sweep-dry','',?,?,?)", (amount, int(not err), time.time()))
    else:
        sig, ok = None, False
        try:
            sig = await sol.send(tx)
            ok = await sol.confirm(sig)
        except Exception as e:
            log.error("sweep send failed: %s", str(e)[:200])
        db.conn().execute("INSERT INTO txs(kind,sig,sol,ok,ts) VALUES('sweep',?,?,?,?)", (sig or "", amount, int(ok), time.time()))
        sol._bal["t"] = 0
        res = (f"Swept {amount:.4f} SOL to {short} (kept {config.SWEEP_FLOOR_SOL} SOL for launches). tx {sig}"
               if ok else f"Sweep of {amount:.4f} SOL to {short} FAILED (sig {sig or 'none'}); will retry tomorrow")
    log.warning(res)
    await tg_bot.alert(res)
    return res
