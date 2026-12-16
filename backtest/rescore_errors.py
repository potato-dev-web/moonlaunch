"""Re-score posts that were lost to an LLM outage (decision error:api / skip:llm-budget during it).

Mirrors the live pipeline (priority bypass for proven accounts and quotes, strict batch triage, Haiku gate, Sonnet)
but never launches, never calls race/gate, and does not touch candidates.decision. Results go to the table
`rescore(cid, triage, score, ts)` of the DB you point it at. Posts are scored without their image (too old to fetch).

Run from the app shell (needs the plan environment, same as main.py):
  .venv\\Scripts\\python.exe backtest\\rescore_errors.py --db <copy.db> [--limit N]
"""
import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
# keep llm_log rows (written by db.log_llm) out of the live meme.db: point the db module at the scratch copy
for _i, _a in enumerate(sys.argv):
    if _a == "--db" and _i + 1 < len(sys.argv):
        os.environ["DB_PATH"] = sys.argv[_i + 1]
import score as scorer  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BATCH = 8
HAIKU_GATE = int(os.getenv("HAIKU_GATE", "25"))
DECISIONS = ("error:api", "skip:llm-budget")


def proven():
    try:
        return frozenset(json.load(open(os.path.join(HERE, "proven_accounts.json"), encoding="utf-8"))["accounts"])
    except Exception:
        return frozenset()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--conc", type=int, default=2)
    a = ap.parse_args()
    db = sqlite3.connect(a.db, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS rescore(cid INTEGER PRIMARY KEY, triage TEXT, score TEXT, ts REAL)")
    db.commit()
    q = ",".join("?" * len(DECISIONS))
    rows = db.execute(f"SELECT id, raw FROM candidates WHERE decision IN ({q}) AND filter_pass=1 "
                      "AND id NOT IN (SELECT cid FROM rescore) ORDER BY id", DECISIONS).fetchall()
    if a.limit:
        rows = rows[:a.limit]
    posts = []
    for r in rows:
        try:
            p = json.loads(r["raw"])
        except Exception:
            continue
        p["_cid"] = r["id"]
        posts.append(p)
    pv = proven()
    prio = [p for p in posts if (p.get("handle") or "").lower() in pv or p.get("kind") == "quote"]
    rest = [p for p in posts if p not in prio]
    print(f"{len(posts)} posts: {len(prio)} bypass triage, {len(rest)} to triage in {-(-len(rest) // BATCH)} calls", flush=True)

    def save(cid, tri, sc):
        db.execute("INSERT OR REPLACE INTO rescore VALUES(?,?,?,?)",
                   (cid, json.dumps(tri) if tri is not None else None, json.dumps(sc) if sc is not None else None,
                    time.time()))
        db.commit()

    sem = asyncio.Semaphore(a.conc)
    stats = {"triaged": 0, "kept": 0, "gate": 0, "sonnet": 0, "err": 0}

    async def score_one(p):
        async with sem:
            try:
                g = await scorer.score(p, model=scorer.HAIKU)
                if g and g["score"] < HAIKU_GATE:
                    g.update(model="haiku")
                    save(p["_cid"], p.get("_tri"), g)
                    stats["gate"] += 1
                    return
                s = await scorer.score(p)
                if s:
                    s["model"] = "sonnet"
                    if g:
                        s["haiku_score"] = g["score"]
                    stats["sonnet"] += 1
                save(p["_cid"], p.get("_tri"), s)
            except scorer.ApiError as e:
                stats["err"] += 1
                print("ApiError:", str(e)[:100], flush=True)

    tasks = []
    for p in prio:
        p["_tri"] = {"keep": True, "reason": "priority: proven/quote"}
        tasks.append(asyncio.create_task(score_one(p)))

    for i in range(0, len(rest), BATCH):
        chunk = rest[i:i + BATCH]
        async with sem:
            try:
                res = await scorer.triage_batch(chunk)
            except scorer.ApiError as e:
                stats["err"] += len(chunk)
                print("triage ApiError:", str(e)[:100], flush=True)
                if stats["err"] > 30:
                    print("too many API errors: stopping (is this the app shell?)")
                    break
                continue
        for p, t in zip(chunk, res):
            stats["triaged"] += 1
            if t is None:
                continue
            p["_tri"] = t
            if not t["keep"]:
                save(p["_cid"], t, None)
                continue
            stats["kept"] += 1
            tasks.append(asyncio.create_task(score_one(p)))
        if (i // BATCH) % 10 == 0:
            print(i + len(chunk), "/", len(rest), stats, flush=True)
    await asyncio.gather(*tasks)
    print("done", stats)


asyncio.run(main())
