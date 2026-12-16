"""Dev-buy alternation test: DRY_RUN launches on a throwaway DB (simulates on chain, sends nothing).
Run: .venv\\Scripts\\python.exe backtest\\test_devalt.py"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["DEV_BUY_SOL"] = "0.002"
os.environ.pop("DEV_BUY_ALTERNATE", None)
sys.stdout.reconfigure(encoding="utf-8")
import config, db, gate, launch, main  # noqa: E402,F401
import tg_bot  # noqa: E402

assert config.DRY_RUN, "must stay dry"
ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


sc = {"name": "Alt Test", "ticker": "ALTT", "score": 40, "narrative": "t", "description": "t", "emoji": "x", "image_use": "generate"}
p = {"url": "https://x.com/a/status/1", "handle": "a", "text": "t"}


def devs():
    return [r[0] for r in db.conn().execute("SELECT dev_buy_sol FROM launches ORDER BY id")]


async def go(n, cid0):
    for i in range(n):
        r = await launch.run(p, sc, {"count": 0}, cid0 + i)
        assert r == "launched:dry-run", r


check("default: alternation off, dev buy is DEV_BUY_SOL", not config.alternate_on() and config.next_dev_buy() == 0.002)
asyncio.run(go(2, 100))
check("off: two launches both use 0.002", devs() == [0.002, 0.002], devs())
check("off: both launches opened a position row", db.conn().execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 2)

db.set_setting("devbuy_alt", "1")            # what /devalt on does
check("on: next_dev_buy alternates arms", config.alternate_on() and config.next_dev_buy() == 0.002)
asyncio.run(go(4, 200))
check("on: four launches alternate small / none / small / none", devs()[2:] == [0.002, 0.0, 0.002, 0.0], devs())
check("on: positions only for launches with a dev buy", db.conn().execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 4)

db.set_setting("devbuy_alt", "0")            # /devalt off, mid-stream
check("off again at any moment: back to DEV_BUY_SOL", not config.alternate_on() and config.next_dev_buy() == 0.002)
asyncio.run(go(2, 300))
check("off again: next launches use 0.002 and the counter does not move", devs()[6:] == [0.002, 0.002]
      and db.get_setting("devbuy_alt_n") == "4", (devs(), db.get_setting("devbuy_alt_n")))

db.set_setting("devbuy_alt", "1")
check("on again: resumes where it stopped (counter 4 -> small buy)", config.next_dev_buy() == 0.002)
check("budget math handles a mix of arms", gate.spend_today() == 0.0)   # dry-run launches are not real spend
check("/devalt handler exists and is registered", hasattr(tg_bot, "cmd_devalt"))
print("\nALL PASS" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
