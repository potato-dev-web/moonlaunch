"""Offline test of the LLM-outage handling in main.py (no network, no Telegram, throwaway DB):
  1. failed LLM calls park posts as retry:llm instead of error:api
  2. failed calls are refunded from the day's LLM budget
  3. exactly ONE 'keep failing' alert after 3 failures, and one 'work again' alert on recovery
  4. retry_once re-feeds the parked posts once calls work, and they get decided
  5. the 09:00 status line reports lost / waiting posts
Run: .venv\\Scripts\\python.exe backtest\\test_llm_retry.py"""
import asyncio
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.stdout.reconfigure(encoding="utf-8")

import db  # noqa: E402
import main  # noqa: E402
import score as scorer  # noqa: E402
import tg_bot  # noqa: E402

alerts = []
mode = {"fail": True}
calls = {"n": 0}


async def fake_alert(msg, *a, **k):
    alerts.append(msg)


async def fake_triage(posts):
    calls["n"] += 1
    if mode["fail"]:
        raise scorer.ApiError("Credit balance is too low")
    return [{"keep": False, "reason": "test"} for _ in posts]


tg_bot.alert = fake_alert
scorer.triage_batch = fake_triage
main.TRIAGE_PACING = False
main.TRIAGE_PRIORITY = False
_orig_sleep = asyncio.sleep
asyncio.sleep = lambda s, *a, **k: _orig_sleep(0.01)        # the 120 s outage pause becomes instant

N = 5
cids = []
for i in range(N):
    p = {"id": f"t{i}", "handle": "tester", "text": f"post {i}", "kind": "post", "followers": 1000}
    cur = db.conn().execute("INSERT INTO candidates(source, ext_id, raw, text, author, filter_pass, ts) "
                            "VALUES('uxento',?,?,?,?,1,?)", (p["id"], json.dumps(p), p["text"], "tester", time.time()))
    cids.append(cur.lastrowid)


def decisions():
    return [r[0] for r in db.conn().execute("SELECT decision FROM candidates ORDER BY id")]


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra)
    if not cond:
        check.failed = True


check.failed = False


async def run():
    loop_task = asyncio.create_task(main.triage_loop())
    for cid in cids:                                    # one post per batch -> 5 failing calls
        p = json.loads(db.conn().execute("SELECT raw FROM candidates WHERE id=?", (cid,)).fetchone()[0])
        p.update(_cid=cid, _t_capture=time.time(), uxento_flag=False, _fast=False)
        await main.triage_q.put(p)
        await _orig_sleep(0.15)
    await _orig_sleep(0.3)
    d = decisions()
    check("1 failed posts parked as retry:llm", d.count("retry:llm") == N and "error:api" not in d, str(d))
    check("2 failed calls refunded from the budget", db.usage_get("llm_calls") == 0, f"llm_calls={db.usage_get('llm_calls')}")
    fail_alerts = [a for a in alerts if "keep failing" in a]
    check("3a exactly one failure alert", len(fail_alerts) == 1, str(alerts))
    check("3b alert names the error", fail_alerts and "Credit balance" in fail_alerts[0])
    # recovery
    mode["fail"] = False
    main._llm_down["bad"] = False
    fed = await main.retry_once()
    check("4a retry_once re-fed the parked posts", fed == N, f"fed={fed}")
    await _orig_sleep(0.6)
    d = decisions()
    check("4b parked posts got decided", d.count("drop:triage") == N, str(d))
    check("3c one 'work again' alert", sum("work again" in a for a in alerts) == 1, str(alerts))
    check("2b successful call counted", db.usage_get("llm_calls") >= 1)
    line = tg_bot._llm_health_line(db.conn())
    check("5 health line renders", "LLM health 24h" in line, line)
    loop_task.cancel()


asyncio.run(run())
print("ALL PASS" if not check.failed else "SOME FAILED")
sys.exit(1 if check.failed else 0)
