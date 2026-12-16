"""/pnl text on a throwaway DB. Run: .venv\\Scripts\\python.exe backtest\\test_pnl.py"""
import asyncio, os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.stdout.reconfigure(encoding="utf-8")
import db, sol, tg_bot, ingest_chain
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n + (f" [{x}]" if x and not c else ""))
async def bal(force=False): return 0.2000
sol.balance_sol = bal
async def main():
    c = db.conn()
    t = await tg_bot.pnl_text()
    check("no launches: says so, wallet delta shown", "No real launches yet" in t and "-0.0135" in t, t)
    now = time.time()
    c.execute("INSERT INTO launches(candidate_id,mint,name,ticker,dev_buy_sol,tx_sigs,dry_run,ts,status) VALUES(1,'MA','Alpha','ALP',0.002,'[]',0,?,'ok')", (now,))
    c.execute("INSERT INTO positions(mint,candidate_id,dev_buy_sol,entry_mcap_sol,created_ts,dry_run) VALUES('MA',1,0.002,30,?,0)", (now,))
    c.execute("INSERT INTO launches(candidate_id,mint,name,ticker,dev_buy_sol,tx_sigs,dry_run,ts,status) VALUES(2,'MB','Beta','BET',0,'[]',0,?,'ok')", (now,))
    c.execute("INSERT INTO launches(candidate_id,mint,name,ticker,dev_buy_sol,tx_sigs,dry_run,ts,status) VALUES(3,'MC','Gamma','GAM',0.002,'[]',0,?,'failed')", (now,))
    c.execute("INSERT INTO outcomes(mint) VALUES('MA')"); c.execute("INSERT INTO outcomes(mint) VALUES('MB')")
    ingest_chain.stats["MA"] = {"last": 60.0, "peak": 60.0, "vol": 10.0}
    ingest_chain.stats["MB"] = {"last": 30.0, "peak": 30.0, "vol": 2.0}
    t = await tg_bot.pnl_text()
    check("shows both real launches, not the failed one", "Alpha" in t and "Beta" in t and "Gamma" not in t, t)
    check("open dev position valued at current price (2x of 0.002 = 0.0040)", "2.00x" in t and "~0.0040" in t, t)
    check("unclaimed fees = volume x 0.3% ((10+2) x 0.003 = 0.0360)", "~0.0360" in t, t)
    want = (0.2000 - 0.21348) + 0.004 + 0.036
    check("estimated result adds wallet change + open tokens + unclaimed fees", f"{want:+.4f}" in t, t)
    check("no-dev coin says so", "no dev buy; volume 2.0" in t, t)
    print("\nALL PASS" if ok else "\nSOME FAILED")
asyncio.run(main())
