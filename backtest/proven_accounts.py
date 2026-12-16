"""Accounts whose posts the market keeps turning into coins -> proven_accounts.json (read by main.py's fast lane).
Input: the CSV from `post_copies.py --csv` (one row per captured post, with its copy count).
Rule: >= MIN_POSTS posts in the last DAYS days, >= MIN_COPIED of them copied, copied share >= MIN_RATE.
Back-test (time split, 15 Dec): posts from such accounts were copied 24% of the time vs ~14% for the rest.
Usage: python backtest/proven_accounts.py backtest/post_copies.csv"""
import csv
import json
import os
import sqlite3
import sys
import time
from collections import defaultdict

DAYS, MIN_POSTS, MIN_COPIED, MIN_RATE = 7, 3, 2, 0.30
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "proven_accounts.json")


def main(path: str):
    c = sqlite3.connect(f"file:{os.path.join(ROOT, 'meme.db')}?mode=ro", uri=True)
    ts = dict(c.execute("SELECT id, ts FROM candidates WHERE source='uxento' AND ts>=?", (time.time() - DAYS * 86400,)))
    A = defaultdict(lambda: [0, 0])
    for r in csv.DictReader(open(path, encoding="utf-8")):
        if int(r["id"]) in ts and r["author"]:
            a = A[r["author"].lower()]
            a[0] += 1
            a[1] += int(r["copies"]) > 0
    proven = {k: {"posts": n, "copied": m} for k, (n, m) in A.items()
              if n >= MIN_POSTS and m >= MIN_COPIED and m / n >= MIN_RATE}
    stats = {k: {"posts": n, "copied": m} for k, (n, m) in A.items() if n >= MIN_POSTS}   # track record for the prompt
    tot = sum(n for n, _ in A.values())
    base = sum(m for _, m in A.values()) / tot if tot else 0
    json.dump({"updated": time.strftime("%Y-%m-%d %H:%M"), "base_rate": round(base, 3), "accounts": proven,
               "stats": stats}, open(OUT, "w"), indent=1)
    print(f"{len(proven)} proven accounts:", ", ".join(f"@{k} {v['copied']}/{v['posts']}" for k, v in
                                                       sorted(proven.items(), key=lambda kv: -kv[1]['copied'])[:25]))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "backtest", "post_copies.csv"))
