"""Do name / ticker shapes predict organic runners? (16 Dec). Read-only, pure Python.
Population: small-dev-buy coins (<= 0.05 SOL) with stream stats, farm names (launched >= N times) removed.
Label: runner = >= 20 SOL volume and >= 20 buyers. Each feature: runner rate with / without it, a 90% bootstrap CI of the
difference, and whether the sign holds in BOTH halves of the data (time split) - only those are worth using.
  .venv\\Scripts\\python backtest\\name_features.py <db> [farm_n=8]"""
import collections
import os
import random
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm  # noqa: E402

db = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 8
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
fs = farm.farm_names(c, N)
rows = []
for name, sym, nn, ts, dev, vol, buyers in c.execute(
        "SELECT k.name, k.symbol, k.name_norm, k.ts, k.initial_buy_sol, s.vol_sol, s.buyers FROM coins k JOIN coin_stats s USING(mint) "
        "ORDER BY k.ts"):
    if dev > 0.05 or nn in fs or vol >= 5000 or not name:
        continue
    rows.append((ts, name or "", sym or "", int(vol >= 20 and buyers >= 20)))
print(f"{len(rows)} coins, base runner rate {100 * sum(r[3] for r in rows) / len(rows):.2f}% (farm names >= {N} launches removed)")

FEATS = {
    "ticker <= 3 chars": lambda n, s: len(s) <= 3,
    "ticker 4 chars": lambda n, s: len(s) == 4,
    "ticker 5-6 chars": lambda n, s: 5 <= len(s) <= 6,
    "ticker >= 8 chars": lambda n, s: len(s) >= 8,
    "name is 1 word": lambda n, s: len(n.split()) == 1,
    "name is 3+ words": lambda n, s: len(n.split()) >= 3,
    "name > 20 chars": lambda n, s: len(n) > 20,
    "ticker == name": lambda n, s: re.sub(r"\W", "", n).lower() == re.sub(r"\W", "", s).lower(),
    "ticker ALL CAPS": lambda n, s: s.isalpha() and s.isupper(),
    "name ALL CAPS": lambda n, s: n.isupper(),
    "ticker lowercase": lambda n, s: s.islower(),
    "has digit": lambda n, s: bool(re.search(r"\d", n + s)),
    "has emoji / non-ascii": lambda n, s: bool(re.search(r"[^\x00-\x7f]", n + s)),
    "name has coin/token": lambda n, s: bool(re.search(r"coin|token", n, re.I)),
    "name has AI": lambda n, s: bool(re.search(r"\bai\b|\bagent\b|gpt", n, re.I)),
    "name has official/team": lambda n, s: bool(re.search(r"official|offical|team|family", n, re.I)),
    "name has doge/pepe/inu/cat/dog": lambda n, s: bool(re.search(r"doge|pepe|inu\b|\bcat|\bdog", n, re.I)),
    "name has $ or punctuation": lambda n, s: bool(re.search(r"[$!?|:#@]", n)),
    "name is a person-like 2 words (Xxxx Xxxx)": lambda n, s: bool(re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", n)),
}


def stats(sub):
    return sum(r[3] for r in sub), len(sub)


def rate(sub):
    k, n = stats(sub)
    return k / n if n else 0.0


random.seed(1)
half = len(rows) // 2
out = []
for f, fn in FEATS.items():
    yes = [r for r in rows if fn(r[1], r[2])]
    no = [r for r in rows if not fn(r[1], r[2])]
    if len(yes) < 150:
        continue
    diffs = []
    for _ in range(300):
        a = random.choices(yes, k=len(yes))
        b = random.choices(no, k=len(no))
        diffs.append(rate(a) - rate(b))
    diffs.sort()
    d = rate(yes) - rate(no)
    h1 = rate([r for r in yes if r in rows[:half]]) - rate(rows[:half]) if False else None
    y1, y2 = [r for r in yes if r[0] < rows[half][0]], [r for r in yes if r[0] >= rows[half][0]]
    n1, n2 = [r for r in no if r[0] < rows[half][0]], [r for r in no if r[0] >= rows[half][0]]
    d1 = rate(y1) - rate(n1) if y1 and n1 else 0
    d2 = rate(y2) - rate(n2) if y2 and n2 else 0
    out.append((f, len(yes), rate(yes), rate(no), d, diffs[15], diffs[285], (d1 > 0) == (d2 > 0) and d1 * d2 != 0))
out.sort(key=lambda x: -abs(x[4]))
print(f"\n{'feature':44s} {'n':>6s} {'with':>6s} {'without':>8s} {'diff':>7s} {'90% CI':>16s} stable-in-both-halves")
for f, n, a, b, d, lo, hi, st in out:
    sig = "  <-- usable" if (lo > 0 or hi < 0) and st else ""
    print(f"{f:44s} {n:6d} {100 * a:5.1f}% {100 * b:7.1f}% {100 * d:+6.1f}% [{100 * lo:+5.1f},{100 * hi:+5.1f}]  {'yes' if st else 'no '}{sig}")
