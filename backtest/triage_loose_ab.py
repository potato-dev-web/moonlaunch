"""A/B for loosening triage: run the LOOSE triage prompt on posts that already went through today's strict triage
(their keep/drop is stored) and compare keep rate and copy rate (a coin on the post's words appeared) per group.

Needs a fresh label file:  .venv\\Scripts\\python backtest\\post_copies.py --db <copy> --csv <labels.csv>
Run with DB_PATH pointing at a COPY of meme.db (llm_log rows are written there):
  set DB_PATH=<copy> & .venv\\Scripts\\python backtest\\triage_loose_ab.py <labels.csv>
Env: AB_N (default 400). Writes backtest/triage_loose_ab.json. Cost: AB_N/8 Haiku calls."""
import asyncio
import csv
import json
import os
import random
import sys

os.environ["TRIAGE_LOOSE"] = "true"   # must be set before score is imported
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402
import score as scorer  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
N = int(os.getenv("AB_N", "400"))


def pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "n/a"


async def main():
    lab = {int(r["id"]): r for r in csv.DictReader(open(sys.argv[1], encoding="utf-8"))}
    rows = db.conn().execute("SELECT id, raw FROM candidates WHERE source='uxento'").fetchall()
    rows = [r for r in rows if r["id"] in lab and lab[r["id"]]["triage_keep"] in ("True", "False", "1", "0")]
    random.seed(11)
    sample = random.sample(rows, min(N, len(rows)))
    posts = []
    for r in sample:
        p = json.loads(r["raw"])
        p["_id"] = r["id"]
        posts.append(p)
    print(f"{len(sample)} posts sampled of {len(rows)} that reached triage", flush=True)
    batches = [posts[i:i + 8] for i in range(0, len(posts), 8)]
    res = await asyncio.gather(*(scorer.triage_batch(b) for b in batches), return_exceptions=True)
    out = []
    for b, rr in zip(batches, res):
        for p, s in zip(b, rr if isinstance(rr, list) else [None] * len(b)):
            L = lab[p["_id"]]
            out.append({"id": p["_id"], "strict_keep": L["triage_keep"] in ("True", "1"),
                        "loose_keep": None if s is None else s["keep"], "copies": int(L["copies"]),
                        "runner": L["runner"] == "True", "reason": s["reason"] if s else None,
                        "text": (p.get("text") or "")[:120]})
    json.dump(out, open(os.path.join(HERE, "triage_loose_ab.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ok = [o for o in out if o["loose_keep"] is not None]
    print(f"{len(ok)}/{len(out)} parsed")
    groups = {
        "all": ok,
        "strict keep": [o for o in ok if o["strict_keep"]],
        "strict drop": [o for o in ok if not o["strict_keep"]],
        "loose keep": [o for o in ok if o["loose_keep"]],
        "loose drop": [o for o in ok if not o["loose_keep"]],
        "loose-only keep (strict dropped)": [o for o in ok if o["loose_keep"] and not o["strict_keep"]],
    }
    print(f"{'group':36s} {'n':>4s} {'share':>6s} {'copied':>7s} {'runner':>7s}")
    for k, g in groups.items():
        print(f"{k:36s} {len(g):4d} {pct(len(g), len(ok)):>6s} {pct(sum(o['copies'] > 0 for o in g), len(g)):>7s} "
              f"{pct(sum(o['runner'] for o in g), len(g)):>7s}")


if __name__ == "__main__":
    asyncio.run(main())
