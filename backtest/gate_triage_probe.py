"""Offline probe (reads a DB copy + labels CSV, calls the LLM, writes JSON next to the CSV; never touches meme.db).
 A) Gate recall: Sonnet-score a random sample of posts the Haiku gate CUT. How many would Sonnet have rated >= MIN?
 B) Triage vs rough score: Haiku 'rough 0-100 score' (triage_score_batch) on a sample of triage-DROPPED and triage-KEPT
    posts; does a high rough score predict copies better than the strict triage keep/drop?
Run from the app shell:  .venv\\Scripts\\python.exe backtest\\gate_triage_probe.py --db copy.db --labels labels.csv --out probe.json"""
import argparse
import asyncio
import csv
import json
import os
import random
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
# keep llm_log rows (written by db.log_llm) out of the live meme.db: point the db module at the scratch copy
for _i, _a in enumerate(sys.argv):
    if _a == "--db" and _i + 1 < len(sys.argv):
        os.environ["DB_PATH"] = sys.argv[_i + 1]
import score as scorer  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--labels", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--gate-n", type=int, default=120)
    ap.add_argument("--drop-n", type=int, default=400)
    ap.add_argument("--kept-n", type=int, default=200)
    a = ap.parse_args()
    random.seed(7)
    lab = {int(r["id"]): r for r in csv.DictReader(open(a.labels, encoding="utf-8"))}
    db = sqlite3.connect(a.db)
    db.row_factory = sqlite3.Row

    def pick(where, n):
        # NOTE: do NOT filter on the label columns: copies_known is >0 only for copied posts (first run did, 16 Dec,
        # and its sample was ~86% copied instead of ~15%)
        ids = [r["id"] for r in db.execute(f"SELECT id FROM candidates WHERE {where}") if r["id"] in lab]
        random.shuffle(ids)
        return ids[:n]

    def post(cid):
        p = json.loads(db.execute("SELECT raw FROM candidates WHERE id=?", (cid,)).fetchone()[0])
        p["_cid"] = cid
        return p

    gate_ids = pick("decision LIKE 'skip:haiku-gate%'", a.gate_n)
    drop_ids = pick("decision='drop:triage'", a.drop_n)
    kept_ids = pick("decision LIKE 'skip:haiku-gate%' OR decision LIKE 'shadow:%' OR decision='skip:below-min'", a.kept_n)
    print(len(gate_ids), len(drop_ids), len(kept_ids), flush=True)
    out = {"gate": [], "rough": []}
    sem = asyncio.Semaphore(2)

    async def sonnet(cid):
        async with sem:
            try:
                s = await scorer.score(post(cid))
                out["gate"].append({"id": cid, "sonnet": s["score"] if s else None})
            except scorer.ApiError as e:
                print("ApiError", str(e)[:80], flush=True)

    await asyncio.gather(*(sonnet(c) for c in gate_ids))
    print("gate done", len(out["gate"]), flush=True)
    ids = [(c, "dropped") for c in drop_ids] + [(c, "kept") for c in kept_ids]
    random.shuffle(ids)
    for i in range(0, len(ids), 8):
        chunk = ids[i:i + 8]
        async with sem:
            try:
                res = await scorer.triage_score_batch([post(c) for c, _ in chunk])
            except scorer.ApiError as e:
                print("ApiError", str(e)[:80], flush=True)
                continue
        for (c, grp), r in zip(chunk, res):
            if r:
                out["rough"].append({"id": c, "group": grp, "rough": r["score"]})
        if (i // 8) % 10 == 0:
            print(i, "/", len(ids), flush=True)
    json.dump(out, open(a.out, "w"))
    print("done", len(out["gate"]), len(out["rough"]))


asyncio.run(main())
