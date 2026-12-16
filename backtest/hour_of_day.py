"""Organic runner rate by hour of day (UTC and the PC's local time). Read-only. Usage: hour_of_day.py <db> [farm_n=8]
With < 3 days of data every hour has only 1-2 samples: treat as a hint, not a schedule."""
import collections
import datetime as dt
import math
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm  # noqa: E402

db, N = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 8
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
fs = farm.farm_names(c, N)
agg = collections.defaultdict(lambda: [0, 0])
posts = collections.defaultdict(lambda: [0, 0])
for ts, nn, vol, buy, dev in c.execute("SELECT k.ts, k.name_norm, s.vol_sol, s.buyers, k.initial_buy_sol FROM coins k JOIN coin_stats s USING(mint)"):
    if dev > 0.05 or nn in fs or vol >= 5000:
        continue
    h = time.localtime(ts).tm_hour
    agg[h][0] += 1
    agg[h][1] += int(vol >= 20 and buy >= 20)
for ts, fp in c.execute("SELECT ts, filter_pass FROM candidates WHERE source='uxento'"):
    h = time.localtime(ts).tm_hour
    posts[h][0] += 1
    posts[h][1] += int(bool(fp))
tot_n = sum(v[0] for v in agg.values()); tot_r = sum(v[1] for v in agg.values())
base = tot_r / tot_n
print(f"local time zone offset UTC{time.strftime('%z')}; base organic runner rate {100*base:.2f}% over {tot_n} coins\n")
print(f"{'local hr':>8s} {'coins':>6s} {'runners':>7s} {'rate':>6s} {'95% CI':>14s} {'feed posts':>10s}")
for h in range(24):
    n, r = agg[h]
    if not n:
        continue
    p = r / n
    z = 1.96
    lo = (p + z*z/(2*n) - z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))) / (1 + z*z/n)
    hi = (p + z*z/(2*n) + z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))) / (1 + z*z/n)
    flag = "  high" if lo > base else "  low" if hi < base else ""
    print(f"{h:8d} {n:6d} {r:7d} {100*p:5.1f}% [{100*lo:4.1f},{100*hi:4.1f}] {posts[h][0]:10d}{flag}")
