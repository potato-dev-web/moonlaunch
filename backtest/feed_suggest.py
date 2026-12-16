"""Weekly feed curation suggestions from the copy back-test (read-only; nothing in Uxento is changed).
ADD:  accounts NOT in your feed whose posts reached us only as quotes/reposts and still got turned into coins.
DROP: feed accounts that posted a lot in the last 7 days and never got a single copy (and aren't proven).
Input: backtest/post_copies.csv (+ candidates.raw for the quoted author). Sends to Telegram with --telegram on Mondays
(or always with --force).
Usage: python backtest/feed_suggest.py [--telegram] [--force]"""
import argparse
import collections
import csv
import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backtest.economics import send_telegram  # noqa: E402

DAYS, ADD_MIN_COPIED, DROP_MIN_POSTS = 7, 2, 12


def suggest() -> str:
    c = sqlite3.connect(f"file:{os.path.join(ROOT, 'meme.db')}?mode=ro", uri=True)
    since = time.time() - DAYS * 86400
    raw = {r[0]: json.loads(r[1]) for r in c.execute("SELECT id, raw FROM candidates WHERE source='uxento' AND ts>=?", (since,))}
    rows = [r for r in csv.DictReader(open(os.path.join(ROOT, "backtest", "post_copies.csv"), encoding="utf-8"))
            if int(r["id"]) in raw]
    feed = collections.Counter(r["author"].lower() for r in rows)
    try:
        proven = set(json.load(open(os.path.join(ROOT, "proven_accounts.json")))["accounts"])
    except Exception:
        proven = set()
    q_seen, q_copied = collections.Counter(), collections.Counter()
    copied_by_author = collections.Counter()
    for r in rows:
        cp = int(r["copies"]) > 0
        copied_by_author[r["author"].lower()] += cp
        qh = (raw[int(r["id"])].get("quoted_handle") or "").lstrip("@").lower()
        if qh and qh not in feed:
            q_seen[qh] += 1
            q_copied[qh] += cp
    add = sorted((h for h in q_copied if q_copied[h] >= ADD_MIN_COPIED), key=lambda h: (-q_copied[h], -q_seen[h]))[:15]
    drop = sorted((h for h, n in feed.items() if n >= DROP_MIN_POSTS and copied_by_author[h] == 0 and h not in proven),
                  key=lambda h: -feed[h])[:15]
    out = [f"Feed suggestions, last {DAYS} days ({len(rows)} posts). Nothing changed: you decide.",
           "ADD (not in your feed; their posts reached us via quotes and got copied):"]
    out += [f"  @{h}: {q_copied[h]} of {q_seen[h]} copied" for h in add] or ["  none"]
    out.append(f"DROP (>= {DROP_MIN_POSTS} posts, never copied):")
    out += [f"  @{h}: {feed[h]} posts, 0 copied" for h in drop] or ["  none"]
    out.append("Matching is fuzzy and a week is short: treat as hints. Reply here and I can apply them in Uxento.")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    text = suggest()
    print(text)
    if a.telegram and (a.force or time.localtime().tm_wday == 0):
        send_telegram(text)
