"""Rank feed accounts by how often their posts' narratives got a coin with real volume (read-only).
Usage: python backtest/account_rank.py [meme.db] [min_posts]
hit        = a copy with >= 5 SOL volume and >= 20 buyers existed in the shadow_eval window
hit_after  = such a copy launched AFTER the post (we could still have been first)
orig       = posts of kind 'post' (not repost/quote/reply) with media: the closest proxy for "made it / brought it first"
likes30    = median likes at ~30 min from eng_log (filled by main.eng_track_loop; empty for older rows)
Small samples lie: look at accounts with several posts and re-run after a few days of data."""
import json
import sqlite3
import statistics
import sys
from collections import defaultdict

db = sys.argv[1] if len(sys.argv) > 1 else "meme.db"
min_posts = int(sys.argv[2]) if len(sys.argv) > 2 else 2
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)


def is_hit(o):
    return (o.get("vol_sol") or 0) >= 5 and (o.get("buyers") or 0) >= 20


A = defaultdict(lambda: {"n": 0, "orig": 0, "hit": 0, "after": 0, "fol": 0, "likes30": []})
for r in c.execute("SELECT s.candidate_id cid, s.others, c.author, c.followers, c.raw FROM shadow_eval s "
                   "JOIN candidates c ON c.id = s.candidate_id WHERE c.source = 'uxento'"):
    a = A[r["author"]] if hasattr(r, "keys") else A[r[2]]
    others = json.loads(r[1] or "[]")
    a["n"] += 1
    a["fol"] = r[3]
    try:
        raw = json.loads(r[4])
        if raw.get("kind") == "post" and raw.get("media"):
            a["orig"] += 1
    except Exception:
        pass
    if any(is_hit(o) for o in others):
        a["hit"] += 1
    if any(is_hit(o) and (o.get("min_after") or 0) > 0 for o in others):
        a["after"] += 1
    e = c.execute("SELECT likes FROM eng_log WHERE candidate_id=? AND mark=30", (r[0],)).fetchone()
    if e:
        a["likes30"].append(e[0])

rows = [(k, v) for k, v in A.items() if v["n"] >= min_posts]
rows.sort(key=lambda kv: (-kv[1]["after"] / kv[1]["n"], -kv[1]["n"]))
print(f"{len(A)} accounts evaluated, {len(rows)} with >= {min_posts} posts")
print(f"{'account':20s} {'followers':>10s} {'posts':>5s} {'orig':>4s} {'hit':>3s} {'hit_after':>9s} {'likes30(med)':>12s}")
for k, v in rows[:40]:
    l30 = int(statistics.median(v["likes30"])) if v["likes30"] else "-"
    print(f"@{k:19s} {v['fol']:>10,} {v['n']:>5d} {v['orig']:>4d} {v['hit']:>3d} {v['after']:>9d} {str(l30):>12s}")
