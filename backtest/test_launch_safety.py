"""Safety-fix tests (16 Dec, from the Opus review): launch lock/recheck, pending row + reconcile, lost reply, caps with
failed rows, daily_pnl, loss stop, sell lock + second-50%, hard max age, entry price, fee state, card text.
Throwaway DB, everything mocked: nothing is sent, no network. Run: .venv\\Scripts\\python.exe backtest\\test_launch_safety.py"""
import asyncio
import importlib
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["DEV_BUY_SOL"] = "0.002"
os.environ.pop("DEV_BUY_ALTERNATE", None)
sys.stdout.reconfigure(encoding="utf-8")
import config, db, gate, launch, sol, tg_bot  # noqa: E402
exits = importlib.import_module("exit")
import ingest_chain as chain  # noqa: E402
from solders.keypair import Keypair  # noqa: E402

ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if (extra and not cond) else ""))


# ---- mocks: nothing leaves this process ----
alerts = []


async def fake_alert(m):
    alerts.append(m)


async def noop(*a, **k):
    return None


class FakeTx:
    def __init__(self, sig):
        self.signatures = [sig]

    def __bytes__(self):
        return b"x"


calls = {"confirm": 0}
KP = Keypair()
tg_bot.alert = fake_alert
tg_bot.launched = noop
tg_bot.reject_all_pending = lambda: None
launch._announce = noop
sol.wallet = lambda: KP


async def fake_bal(force=False):
    return 1.0


sol.balance_sol = fake_bal


async def fake_build(body):
    return b"raw"


launch._build_create = fake_build
sol.sign = lambda raw, *k: FakeTx("SIG" + str(time.time_ns()))


async def fake_uri(cid, sc, p, png):
    return "uri"


launch._get_uri = fake_uri
launch.art.coin_image = lambda sc: "x.png"
config.PINATA_JWT = "x"
config.DRY_RUN = False
config.MODE = "approve"
DAY = 86400
SC = lambda n: {"name": n, "ticker": n[:4].upper(), "score": 50}
P = lambda dev: {"url": "https://x.com/a/status/1", "handle": "a", "text": "t", "_dev": dev}


def launch_rows():
    return [dict(r) for r in db.conn().execute("SELECT * FROM launches ORDER BY id")]


def set_send(mode, state):
    async def send(tx):
        if mode == "ok":
            return str(tx.signatures[0])
        if mode == "net":
            raise RuntimeError("network failure")
        raise RuntimeError("rpc sendTransaction: simulation failed")

    async def cstate(sig, mint=None, timeout=60, rebroadcast=None):
        calls["confirm"] += 1
        return state

    sol.send, sol.confirm_state = send, cstate


async def go(name, dev, mode, state):
    set_send(mode, state)
    n0 = calls["confirm"]
    r = await launch.run(P(dev), SC(name), {"count": 0}, 1000 + len(launch_rows()))
    return r, calls["confirm"] - n0


async def main():
    # --- recheck ---
    check("recheck passes with caps free", await gate.recheck(P(0.002), SC("Alpha")) is None)
    config.MODE = "shadow"
    check("recheck blocks when mode went back to shadow", await gate.recheck(P(0.002), SC("Alpha")) == "skip:mode-changed")
    config.MODE = "approve"

    # --- a: normal real launch ---
    r, _ = await go("Alpha", 0.002, "ok", "ok")
    row = launch_rows()[-1]
    check("real launch ok: status ok, sig stored, position opened", r.startswith("launched:") and row["status"] == "ok"
          and row["dry_run"] == 0 and row["dev_buy_sol"] == 0.002 and db.conn().execute("SELECT COUNT(*) FROM positions WHERE mint=?", (row["mint"],)).fetchone()[0] == 1, (r, row))
    check("duplicate name is now blocked by already_launched", gate.already_launched(SC("Alpha")))
    check("recheck sees the new launch (duplicate)", await gate.recheck(P(0.002), SC("Alpha")) == "skip:already-launched")

    # --- b: confirm says failed ---
    n_before = gate.launches_today()
    r, _ = await go("Bravo", 0.002, "ok", "failed")
    row = launch_rows()[-1]
    check("failed tx: error + status failed", r.startswith("error:launch(tx failed") and row["status"] == "failed", (r, row["status"]))
    check("failed launch is not counted by caps or duplicate guard", gate.launches_today() == n_before and not gate.already_launched(SC("Bravo")))
    check("failed launch opened no position", db.conn().execute("SELECT COUNT(*) FROM positions WHERE mint=?", (row["mint"],)).fetchone()[0] == 0)

    # --- c: lost reply: send raises a network error, coin is on chain ---
    r, n = await go("Charlie", 0.0, "net", "ok")
    row = launch_rows()[-1]
    check("lost reply: coin recorded as launched (not failed)", r.startswith("launched:") and row["status"] == "ok" and n == 1, (r, row["status"], n))
    check("no dev buy: no position row", db.conn().execute("SELECT COUNT(*) FROM positions WHERE mint=?", (row["mint"],)).fetchone()[0] == 0)

    # --- d: node rejects the send: nothing landed, no confirm wait ---
    r, n = await go("Delta", 0.002, "rpc", "unknown")
    row = launch_rows()[-1]
    check("rpc rejection: failed at once, confirm not even tried", r.startswith("error:launch(tx failed") and row["status"] == "failed" and n == 0, (r, n))

    # --- e: confirm times out -> unknown, still counted, then reconciled ---
    alerts.clear()
    cnt0 = gate.launches_today()
    arm0 = db.get_setting("devbuy_alt_n", "0")
    r, _ = await go("Echo", 0.002, "ok", "unknown")
    row = launch_rows()[-1]
    check("timeout: status unknown, user alerted, counted in caps", row["status"] == "unknown" and alerts and gate.launches_today() == cnt0 + 1
          and gate.already_launched(SC("Echo")), (row["status"], len(alerts)))
    check("unknown: no position yet, alternation not advanced", db.conn().execute("SELECT COUNT(*) FROM positions WHERE mint=?", (row["mint"],)).fetchone()[0] == 0
          and db.get_setting("devbuy_alt_n", "0") == arm0)
    check("reconcile skips a row younger than 2 min", await launch.reconcile_pending() == 0)
    db.conn().execute("UPDATE launches SET ts=? WHERE mint=?", (time.time() - 300, row["mint"]))
    set_send("ok", "ok")
    check("reconcile settles it as ok and opens the position", await launch.reconcile_pending() == 1
          and launch_rows()[-1]["status"] == "ok"
          and db.conn().execute("SELECT COUNT(*) FROM positions WHERE mint=?", (row["mint"],)).fetchone()[0] == 1)

    # --- f: unknown for >10 min -> failed ---
    r, _ = await go("Foxtrot", 0.0, "ok", "unknown")
    row = launch_rows()[-1]
    db.conn().execute("UPDATE launches SET ts=? WHERE mint=?", (time.time() - 700, row["mint"]))
    set_send("ok", "unknown")
    await launch.reconcile_pending()
    check("unknown for 10+ min with no coin: settled as failed", launch_rows()[-1]["status"] == "failed")

    # --- lock: two approvals in parallel run one at a time ---
    order = []

    async def slow(name):
        async with launch.LOCK:
            order.append(("in", name))
            await asyncio.sleep(0.05)
            order.append(("out", name))

    await asyncio.gather(slow("a"), slow("b"))
    check("launch.LOCK serialises parallel approvals", [x[0] for x in order] == ["in", "out", "in", "out"], order)

    # --- caps: max launches + budget re-checked under the lock ---
    config.MAX_LAUNCHES_PER_DAY = gate.launches_today()
    check("recheck: daily launch cap", await gate.recheck(P(0.002), SC("Zulu")) == "skip:max-launches")
    config.MAX_LAUNCHES_PER_DAY = 99
    config.DAILY_SOL_BUDGET = 0.022        # above the net loss so far (the kill switch must not fire first), below what one more launch would commit
    rb = await gate.recheck(P(0.002), SC("Zulu")); config.MODE = "approve"
    check("recheck: budget", rb == "skip:budget", (rb, gate.spend_today(), gate.net_pnl_today()))
    config.DAILY_SOL_BUDGET = 0.5

    # --- sol.send: lost reply -> asks the network, returns the local signature ---
    real_rpc = sol.rpc
    seen = {}

    async def rpc_lost(method, params):
        if method == "sendTransaction":
            raise RuntimeError("network failure")
        if method == "getSignatureStatuses":
            return {"value": [seen.get("st")]}
        raise AssertionError(method)

    importlib.reload(sol)          # real send/confirm_state back (the module was mocked above)
    sol.rpc = rpc_lost
    sol._last_send = 0
    seen["st"] = {"err": None, "confirmationStatus": "confirmed"}
    got = await sol.send(FakeTx("LOCALSIG"))
    check("sol.send returns the local signature when the reply was lost but the tx is on chain", got == "LOCALSIG", got)
    seen["st"] = None
    sol._last_send = 0
    try:
        await sol.send(FakeTx("LOCALSIG"))
        check("sol.send raises when the tx is nowhere", False)
    except RuntimeError:
        check("sol.send raises when the tx is nowhere", True)
    seen["st"] = {"err": {"InstructionError": 1}}
    check("confirm_state: on-chain error -> failed", await sol.confirm_state("S", None, 0) == "failed")
    seen["st"] = None

    async def rpc_none(method, params):
        if method == "getSignatureStatuses":
            return {"value": [None]}
        return {"value": {"lamports": 1}}      # getAccountInfo: the mint exists

    sol.rpc = rpc_none
    check("confirm_state: no status but the mint account exists -> ok", await sol.confirm_state("S", "MINT", 0) == "ok")

    async def rpc_nothing(method, params):
        return {"value": [None]} if method == "getSignatureStatuses" else {"value": None}

    sol.rpc = rpc_nothing
    check("confirm_state: nothing found -> unknown", await sol.confirm_state("S", "MINT", 0) == "unknown")
    # --- rebroadcast: a tx the node accepted but never landed gets re-sent until it lands ---
    sends = {"n": 0}
    async def rpc_drop(method, params):
        if method == "sendTransaction":
            sends["n"] += 1
            assert params[1]["skipPreflight"] is True
            return "LOCALSIG"
        if method == "getSignatureStatuses":
            return {"value": [{"err": None, "confirmationStatus": "confirmed"} if sends["n"] >= 3 else None]}
        raise AssertionError(method)
    sol.rpc = rpc_drop
    sol._last_send = 0
    real_sleep = asyncio.sleep
    async def fast_sleep(t): await real_sleep(0)
    sol.asyncio.sleep = fast_sleep
    st = await sol.confirm_state("LOCALSIG", None, 60, rebroadcast=FakeTx("LOCALSIG"))
    sol.asyncio.sleep = real_sleep
    check("confirm_state re-sends the same tx until it lands (landed on the 3rd send)", st == "ok" and sends["n"] == 3, (st, sends))
    sol.rpc = real_rpc
    from solders.transaction import VersionedTransaction
    from solders.message import Message
    from solders.system_program import transfer, TransferParams
    from solders.hash import Hash
    msg = Message.new_with_blockhash([transfer(TransferParams(from_pubkey=KP.pubkey(), to_pubkey=Keypair().pubkey(), lamports=1))], KP.pubkey(), Hash.default())
    vt = VersionedTransaction(msg, [KP])
    check("a signed solders tx exposes its local signature (and it survives bytes round-trip)",
          len(str(vt.signatures[0])) > 40 and VersionedTransaction.from_bytes(bytes(vt)).signatures[0] == vt.signatures[0])

    # --- daily_pnl / loss stop ---
    c = db.conn()
    c.execute("DELETE FROM launches"); c.execute("DELETE FROM outcomes"); c.execute("DELETE FROM positions")
    now = time.time()

    def mk(mint, dev, status="ok", fees=0.0, sold=None, vol=0.0, age_h=0.0):
        c.execute("INSERT INTO launches(candidate_id,mint,name,ticker,dev_buy_sol,tx_sigs,dry_run,ts,status) VALUES(1,?,?,?,?,'[]',0,?,?)",
                  (mint, mint, mint, dev, now - age_h * 3600, status))
        c.execute("INSERT OR IGNORE INTO outcomes(mint, fees_earned_sol) VALUES(?,?)", (mint, fees))
        if dev > 0:
            c.execute("INSERT OR REPLACE INTO positions(mint,candidate_id,dev_buy_sol,entry_mcap_sol,created_ts,sold_all,dry_run) VALUES(?,?,?,?,?,?,0)",
                      (mint, 1, dev, 30, now, 1 if sold is not None else 0))
            if sold is not None:
                c.execute("UPDATE outcomes SET dev_pnl_sol=? WHERE mint=?", (sold, mint))
        if vol:
            c.execute("INSERT OR REPLACE INTO coin_stats(mint, vol_sol) VALUES(?,?)", (mint, vol))

    mk("m1", 0.002)                     # unsold dev buy counts as lost: -0.002 - 0.0052
    mk("m2", 0.0)                       # no dev buy: -0.003
    mk("m3", 0.002, sold=0.001, fees=0.01)   # sold with +0.001, fees 0.01: 0.01 + 0.001 - 0.0052
    mk("m4", 0.002, status="failed")    # never counted
    net = c.execute("SELECT net FROM daily_pnl").fetchone()[0]
    want = (-0.002 - 0.0052) + (-0.003) + (0.01 + 0.001 - 0.0052)
    check("daily_pnl: dev buy counted once, create cost counted, failed excluded", abs(net - want) < 1e-9, (net, want))

    c.execute("DELETE FROM launches"); c.execute("DELETE FROM positions"); c.execute("DELETE FROM outcomes")
    for i in range(config.LOSS_STOP_MIN_LAUNCHES):
        mk(f"d{i}", 0.002, age_h=5)
    ls = gate.loss_stop_status()
    check("loss stop: min launches with a dev buy not yet over the limit (0.058 vs 0.06 limit would be borderline)",
          ls["n"] == config.LOSS_STOP_MIN_LAUNCHES and ls["net"] > -config.LOSS_STOP_SOL, ls)
    for i in range(4):
        mk(f"e{i}", 0.002, age_h=5)
    ls = gate.loss_stop_status()
    check("loss stop: 10 dev-buy launches with no income do exceed it", ls["net"] < -config.LOSS_STOP_SOL, ls)
    c.execute("DELETE FROM launches"); c.execute("DELETE FROM positions"); c.execute("DELETE FROM outcomes")
    for i in range(23):
        mk(f"n{i}", 0.0, age_h=5)
    ls = gate.loss_stop_status()
    check("loss stop CAN trip with no dev buy (23 launches, no income)", ls["n"] >= config.LOSS_STOP_MIN_LAUNCHES and ls["net"] < -config.LOSS_STOP_SOL, ls)
    mk("late", 0.0, status="failed", age_h=5)
    check("failed rows are not in the loss stop", gate.loss_stop_status()["n"] == 23)

    # --- card text keeps the dev-buy line within the 1000-char cut ---
    long = {"name": "Long", "ticker": "LONG", "score": 50, "reason": "x" * 900, "description": "y" * 900, "narrative": "z" * 900}
    txt = gate.card_text({"handle": "a", "text": "w" * 500, "url": "u" * 200, "_dev": 0.0}, long, {"count": 0, "examples": []}, 7)
    check("card text: dev buy shown first and under 1000 chars", len(txt) <= 1000 and "Dev buy 0.0 SOL" in txt.split("\n")[1], len(txt))

    # --- exits ---
    c.execute("DELETE FROM launches"); c.execute("DELETE FROM positions"); c.execute("DELETE FROM outcomes")

    def pos(mint, created_age_min=1.0, entry=0.0):
        c.execute("INSERT OR REPLACE INTO positions(mint,candidate_id,dev_buy_sol,entry_mcap_sol,created_ts,dry_run) VALUES(?,?,?,?,?,1)",
                  (mint, 1, 0.002, entry, time.time() - created_age_min * 60))
        c.execute("INSERT OR IGNORE INTO outcomes(mint) VALUES(?)", (mint,))

    pos("X1")
    r1 = await exits.manual_sell("X1", 50)
    r2 = await exits.manual_sell("X1", 50)
    p1 = dict(c.execute("SELECT * FROM positions WHERE mint='X1'").fetchone())
    check("second 50% sells half of what is left and keeps the position open", p1["sold_all"] == 0 and abs(p1["left_frac"] - 0.25) < 1e-9, p1)
    r3 = await exits.manual_sell("X1", 100)
    check("100% closes it; further taps say already sold", c.execute("SELECT sold_all FROM positions WHERE mint='X1'").fetchone()[0] == 1
          and (await exits.manual_sell("X1", 100)).startswith("Already"))
    pos("X2")
    a, b = await asyncio.gather(exits.manual_sell("X2", 100), exits.manual_sell("X2", 100))
    check("two parallel full sells: exactly one happens", sorted([a.startswith("DRY_RUN"), b.startswith("Already")]) == [True, True], (a, b))

    pos("X3", created_age_min=config.EXIT_HARD_MAX_MIN + 5)
    await exits.check_positions()
    check("hard max age sells the position even without stats", c.execute("SELECT sold_all FROM positions WHERE mint='X3'").fetchone()[0] == 1)

    pos("X4")
    db.add_coin("X4", "n", "t", "cr", 0.002, 30.0, "u")
    chain.stats["X4"] = {"last": 61.0, "peak": 61.0, "vol": 2.0}
    await exits.check_positions()
    p4 = dict(c.execute("SELECT * FROM positions WHERE mint='X4'").fetchone())
    check("entry price = stored create mcap (30), so 61 is a 2x and sells 50%", p4["entry_mcap_sol"] == 30.0 and p4["sold50"] == 1 and abs(p4["left_frac"] - 0.5) < 1e-9, p4)

    # --- fee state survives a restart ---
    exits._accrued["sol"] = 0.0123
    exits._fee_vol["Z"] = 4.5
    exits._save_fee_state()
    exits._accrued["sol"] = 0.0
    exits._fee_vol.clear()
    exits._fee_loaded["v"] = False
    exits._load_fee_state()
    check("fee estimate is restored from the settings table", abs(exits._accrued["sol"] - 0.0123) < 1e-12 and exits._fee_vol.get("Z") == 4.5)

    # --- telegram concurrency ---
    from telegram.ext import Application
    try:
        Application.builder().token("1:x").concurrent_updates(True).build()
        check("telegram builder accepts concurrent_updates", True)
    except Exception as e:
        check("telegram builder accepts concurrent_updates", False, e)

    print("\nALL PASS" if ok else "\nSOME FAILED")
    return ok


sys.exit(0 if asyncio.run(main()) else 1)
