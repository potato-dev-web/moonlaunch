"""Does theme memory predict anything? Joins theme_log (written at post time) with the copy/runner labels.
Run after >= 3 days of data:
  .venv\\Scripts\\python backtest\\post_copies.py --db <copy> --csv <labels.csv>
  .venv\\Scripts\\python backtest\\theme_eval.py <copy> <labels.csv>
Compares copied / break-even / runner rate for posts whose best theme word had earlier runners vs not."""
import csv
import sqlite3
import sys

db, labels = sys.argv[1], sys.argv[2]
lab = {int(r["id"]): r for r in csv.DictReader(open(labels, encoding="utf-8"))}
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
rows = [(r[0], r[1], r[2], r[3]) for r in c.execute("SELECT cid, coins, runners, be FROM theme_log")]
rows = [r for r in rows if r[0] in lab]
print(f"{len(rows)} posts with theme data")


def band(r):
    cid, coins, runners, be = r
    rate = runners / coins if coins else 0
    return ("no earlier runner" if runners == 0 else "1-2 runners" if runners <= 2 else
            "3+ runners, rate<10%" if rate < 0.10 else "3+ runners, rate>=10%")


groups = {}
for r in rows:
    groups.setdefault(band(r), []).append(lab[r[0]])
print(f"{'group':26s} {'n':>5s} {'copied':>7s} {'b-even':>7s} {'runner':>7s}")
for k in ("no earlier runner", "1-2 runners", "3+ runners, rate<10%", "3+ runners, rate>=10%"):
    g = groups.get(k, [])
    n = len(g)
    if n:
        print(f"{k:26s} {n:5d} {100*sum(int(x['copies'])>0 for x in g)/n:6.1f}% {100*sum(x['breakeven']=='True' for x in g)/n:6.1f}% "
              f"{100*sum(x['runner']=='True' for x in g)/n:6.1f}%")
