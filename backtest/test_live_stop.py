"""/live and /stop handlers with fake Telegram objects on a throwaway DB. Nothing is sent. Run: .venv\\Scripts\\python.exe backtest\\test_live_stop.py"""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.stdout.reconfigure(encoding="utf-8")
import config, db, sol, tg_bot
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n + (f" [{x}]" if x and not c else ""))
sent = []
class Msg:
    async def reply_text(self, t, reply_markup=None): sent.append((t, reply_markup))
class Q:
    data = "live:confirm"
    async def answer(self, *a, **k): pass
    async def edit_message_text(self, t, **k): sent.append((t, None))
class Upd:
    message = Msg(); callback_query = Q()
class Ctx: args = []
tg_bot._ok = lambda u: True
tg_bot.reject_all_pending = lambda: sent.append(("rejected", None))
async def bal(force=False): return 0.2
sol.balance_sol = bal
config.PINATA_JWT = "x"
async def main():
    check("starts dry + shadow", config.DRY_RUN and config.MODE == "shadow")
    await tg_bot.cmd_live(Upd(), Ctx())
    check("/live only asks (still dry, still shadow)", config.DRY_RUN and config.MODE == "shadow" and sent[-1][1] is not None, sent[-1][0][:60])
    await tg_bot.on_button(Upd(), Ctx())
    check("confirm tap: live + approve + persisted", (not config.DRY_RUN) and config.MODE == "approve" and db.get_setting("live_run") == "1" and db.get_setting("killed") == "0")
    await tg_bot.cmd_live(Upd(), Ctx())
    check("/live when live says already live", "Already live" in sent[-1][0])
    await tg_bot.cmd_stop(Upd(), Ctx())
    check("/stop: shadow + dry + cleared", config.DRY_RUN and config.MODE == "shadow" and db.get_setting("live_run") == "0" and db.get_setting("killed") == "1")
    async def low(force=False): return 0.005
    sol.balance_sol = low
    await tg_bot.cmd_live(Upd(), Ctx())
    check("/live refuses when the wallet is too low", "Not going live" in sent[-1][0] and config.DRY_RUN)
    print("\nALL PASS" if ok else "\nSOME FAILED")
asyncio.run(main())
