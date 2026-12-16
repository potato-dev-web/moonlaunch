"""A/B: re-score posts that Sonnet already scored, with Haiku, using the SAME prompt and input block.
Writes backtest/haiku_vs_sonnet.json. Run with DB_PATH pointing at a COPY of meme.db (log_llm writes to it).
Usage: set DB_PATH=<copy> && .venv\\Scripts\\python backtest\\haiku_vs_sonnet.py"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402
import score as scorer  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "haiku_vs_sonnet.json")


async def one(row):
    sonnet = json.loads(row["score"])
    p = json.loads(row["raw"])
    p["hot"] = sonnet.get("hot")
    p["uxento_flag"] = bool(db.get_suggestion(p.get("id")))
    t = time.time()
    try:
        h = await scorer._ask(scorer.HAIKU, scorer.SCORE_SYSTEM, scorer._post_block(p), 700)
        err = None
    except scorer.ApiError as e:
        h, err = None, str(e)[:120]
    return {"id": row["id"], "author": row["author"], "text": (row["text"] or "")[:200], "sonnet": sonnet,
            "haiku": h, "error": err, "haiku_s": round(time.time() - t, 1)}


async def main():
    rows = db.conn().execute("SELECT id, author, text, raw, score FROM candidates "
                             "WHERE score LIKE '{%' ORDER BY id").fetchall()
    print(f"{len(rows)} Sonnet-scored posts", flush=True)
    results = await asyncio.gather(*(one(r) for r in rows))   # scorer limits CLI calls to 2 at a time
    json.dump(results, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"done: {sum(r['haiku'] is not None for r in results)} ok, {sum(r['error'] is not None for r in results)} errors")


if __name__ == "__main__":
    asyncio.run(main())
