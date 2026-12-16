"""Theme heat / saturation / corroboration back-test (16 Dec). Read-only.

For every post that passed the rule filter, rebuild at the moment of the post (only data from BEFORE it):
  n30 / n180   coins created in the last 30 / 180 min whose name or ticker shares a SPECIFIC word with the post
  runner       such a coin created 15 min - 6 h earlier that had already run (>= 20 buyers and >= 10 SOL in its first 15 min)
  corr         distinct OTHER accounts that posted a SPECIFIC word of this post in the last 60 min (feed-side corroboration)
and compare them with the outcome labels (copied / runner copy) from post_copies.py.

  .venv\\Scripts\\python backtest\\post_copies.py --db <copy> --csv <labels.csv>
  .venv\\Scripts\\python backtest\\theme2_eval.py <copy> <labels.csv>
"""
import bisect
import collections
import csv
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import theme  # noqa: E402

db, labels = sys.argv[1], sys.argv[2]
lab = {int(r["id"]): r for r in csv.DictReader(open(labels, encoding="utf-8"))}
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
c.row_factory = sqlite3.Row

# ---- coin side
stat = {r["mint"]: r for r in c.execute("SELECT mint, vol_sol, buyers, vol_sol_first15 FROM coin_stats")}
FARM_N = int(sys.argv[3]) if len(sys.argv) > 3 else 0     # drop coins whose exact name was launched >= N times (backtest/farm.py)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm  # noqa: E402
farm_set = farm.farm_names(c, FARM_N) if FARM_N else set()
idx = collections.defaultdict(list)          # key -> [(ts, mint)] sorted
for r in c.execute("SELECT mint, name, symbol, ts, name_norm FROM coins ORDER BY ts"):
    if r["name_norm"] in farm_set:
        continue
    for k in theme._coin_keys(r["name"], r["symbol"]):
        idx[k].append((r["ts"], r["mint"]))
MAX_COINS = 150                               # a key on more coins than this over the window is generic (cat, dog ...)
spec_coin = {k for k, v in idx.items() if len(v) <= MAX_COINS}

# ---- feed side
posts = c.execute("SELECT id, ts, author, text, filter_pass FROM candidates WHERE source='uxento' ORDER BY ts").fetchall()
fidx = collections.defaultdict(list)         # key -> [(ts, author)]
pw = {}
for r in posts:
    ws = theme.words(theme.clean(r["text"]))
    pw[r["id"]] = ws
    for k in ws:
        fidx[k].append((r["ts"], (r["author"] or "").lower()))
MAX_AUTHORS = 40
spec_feed = {k for k, v in fidx.items() if len({a for _, a in v}) <= MAX_AUTHORS}


def ran(m):
    s = stat.get(m)
    return bool(s) and s["buyers"] >= 20 and (s["vol_sol_first15"] or 0) >= 10


def feats(r):
    ws = pw[r["id"]]
    t = r["ts"]
    keys = [k for k in ws if k in spec_coin]
    mints30, mints180, run6 = set(), set(), set()
    for k in keys:
        L = idx[k]
        lo = bisect.bisect_left(L, (t - 6 * 3600, ""))
        hi = bisect.bisect_left(L, (t, ""))
        for ts, m in L[lo:hi]:
            age = t - ts
            if age <= 1800:
                mints30.add(m)
            if age <= 10800:
                mints180.add(m)
            if age >= 900 and ran(m):
                run6.add(m)
    me = (r["author"] or "").lower()
    auth = set()
    for k in ws:
        if k not in spec_feed:
            continue
        L = fidx[k]
        lo = bisect.bisect_left(L, (t - 3600, ""))
        hi = bisect.bisect_left(L, (t, ""))
        auth |= {a for _, a in L[lo:hi] if a != me}
    return len(mints30), len(mints180), len(run6), len(auth), len(keys)


rows = []
for r in posts:
    if not r["filter_pass"] or r["id"] not in lab:
        continue
    n30, n180, nrun, corr, nk = feats(r)
    rows.append((r["id"], n30, n180, nrun, corr, nk))
print(f"{len(rows)} filter-passed posts with labels")


def rate(ids, field):
    g = [lab[i] for i in ids]
    n = len(g)
    if not n:
        return "     0"
    if field == "copied":
        v = sum(int(x["copies"]) > 0 for x in g)
    else:
        v = sum(x["runner"] == "True" for x in g)
    return f"{100 * v / n:5.1f}%"


def table(title, groups):
    print(f"\n{title}\n{'group':34s} {'n':>5s} {'copied':>7s} {'runner':>7s}")
    for name, ids in groups:
        print(f"{name:34s} {len(ids):5d} {rate(ids, 'copied'):>7s} {rate(ids, 'runner'):>7s}")


allids = [r[0] for r in rows]
table("BASE", [("all filter-passed", allids)])
table("SATURATION: a matching coin had already run (15 min - 6 h before)", [
    ("no earlier runner", [r[0] for r in rows if r[3] == 0]),
    ("1 earlier runner", [r[0] for r in rows if r[3] == 1]),
    ("2+ earlier runners", [r[0] for r in rows if r[3] >= 2])])
table("HEAT (no earlier runner only): coins on the theme in the last 30 min", [
    ("0 coins in 180 min (cold)", [r[0] for r in rows if r[3] == 0 and r[2] == 0]),
    ("1-3 in 30 min (warming)", [r[0] for r in rows if r[3] == 0 and 1 <= r[1] <= 3]),
    ("4-10 in 30 min (hot)", [r[0] for r in rows if r[3] == 0 and 4 <= r[1] <= 10]),
    (">10 in 30 min (crowded)", [r[0] for r in rows if r[3] == 0 and r[1] > 10]),
    ("older coins only (0 in 30, >0 in 180)", [r[0] for r in rows if r[3] == 0 and r[1] == 0 and r[2] > 0])])
table("CORROBORATION: other accounts posting the same specific word in the last 60 min", [
    ("0 others", [r[0] for r in rows if r[4] == 0]),
    ("1-2 others", [r[0] for r in rows if 1 <= r[4] <= 2]),
    ("3-5 others", [r[0] for r in rows if 3 <= r[4] <= 5]),
    ("6+ others", [r[0] for r in rows if r[4] >= 6])])
table("COMBINED: corroborated (3+ accounts) and no runner yet, by heat", [
    ("3+ acct, cold", [r[0] for r in rows if r[4] >= 3 and r[3] == 0 and r[2] == 0]),
    ("3+ acct, warming/hot", [r[0] for r in rows if r[4] >= 3 and r[3] == 0 and r[1] >= 1]),
    ("3+ acct, runner exists", [r[0] for r in rows if r[4] >= 3 and r[3] >= 1]),
    ("<3 acct, cold", [r[0] for r in rows if r[4] < 3 and r[3] == 0 and r[2] == 0])])
