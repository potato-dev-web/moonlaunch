"""A/B for item 7: does a batch Haiku *score* separate posts the market copies better than today's keep/drop triage?
Sample: posts that passed the rule filter and reached triage, with the copy label from backtest/post_copies.csv.
New variant: same batch call (8 posts), answer is a 0-100 score per post. Writes backtest/triage_ab.json.
Run with DB_PATH pointing at a COPY of meme.db (llm_log rows are written there)."""
import asyncio
import csv
import json
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402
import score as scorer  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
N = int(os.getenv("AB_N", "400"))


async def main():
    lab = {int(r["id"]): r for r in csv.DictReader(open(os.path.join(HERE, "post_copies.csv"), encoding="utf-8"))}
    rows = db.conn().execute("SELECT id, raw, decision FROM candidates WHERE source='uxento' AND (decision LIKE 'drop:triage%' "
                             "OR decision LIKE 'skip:%' OR decision LIKE 'shadow:%') AND decision NOT LIKE 'skip:small%' "
                             "AND decision NOT LIKE 'skip:stale%'").fetchall()
    rows = [r for r in rows if r["id"] in lab and not (r["decision"] or "").startswith("skip:llm-budget")]
    random.seed(7)
    sample = random.sample(rows, min(N, len(rows)))
    posts = []
    for r in sample:
        p = json.loads(r["raw"])
        p["_id"] = r["id"]
        posts.append(p)
    print(f"{len(sample)} posts sampled of {len(rows)}", flush=True)
    batches = [posts[i:i + 8] for i in range(0, len(posts), 8)]
    res = await asyncio.gather(*(scorer.triage_score_batch(b) for b in batches), return_exceptions=True)
    out = []
    for b, rr in zip(batches, res):
        for p, s in zip(b, rr if isinstance(rr, list) else [None] * len(b)):
            L = lab[p["_id"]]
            out.append({"id": p["_id"], "decision": L["decision"], "copies": int(L["copies"]),
                        "runner": L["runner"] == "True", "new_score": s["score"] if s else None,
                        "reason": s["reason"] if s else None, "text": (p.get("text") or "")[:120]})
    json.dump(out, open(os.path.join(HERE, "triage_ab.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ok = [o for o in out if o["new_score"] is not None]
    print(f"done: {len(ok)}/{len(out)} scored")


if __name__ == "__main__":
    asyncio.run(main())
