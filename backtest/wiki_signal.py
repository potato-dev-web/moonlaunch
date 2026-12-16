"""Does a Wikipedia 'top read yesterday' match predict coin runners? (16 Dec). Daily resolution only (public pageviews API).
For a coin created on UTC day D we use the top-1000 articles of day D-1 (known at the start of D): a coin 'matches' when
ALL significant words of an article title (>= 4 letters, 1-3 words) appear in the coin's name/ticker. Compare organic runner
rates (farm names removed). Usage: python wiki_signal.py <db> [farm_n=8]"""
import collections
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import farm  # noqa: E402
import theme  # noqa: E402

db, N = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 8
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
fs = farm.farm_names(c, N)
rows = [(r[0], r[1] or "", r[2] or "", r[3], r[4]) for r in c.execute(
    "SELECT k.ts, k.name, k.symbol, k.initial_buy_sol, s.vol_sol*(s.buyers>=20) FROM coins k JOIN coin_stats s USING(mint) "
    "WHERE k.initial_buy_sol<=0.05 AND s.vol_sol<5000 AND k.name_norm NOT IN (%s)" % ",".join("?" * len(fs)), tuple(fs))] if fs else []
days = sorted({dt.datetime.fromtimestamp(r[0], dt.timezone.utc).date() for r in rows})
print("coin days (UTC):", [str(d) for d in days])
SKIP = re.compile(r"^(Main_Page|Special:|Wikipedia:|Portal:|Help:|Category:|Template:|File:|Talk:|Deaths_in_|List_of_|\.)")


def top(day):
    f = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"wiki_top_{day}.json")
    if not os.path.exists(f):
        u = f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/{day:%Y/%m/%d}"
        req = urllib.request.Request(u, headers={"User-Agent": "moonlaunch-research/1.0"})
        open(f, "wb").write(urllib.request.urlopen(req, timeout=30).read())
    items = json.load(open(f))["items"][0]["articles"]
    return [(a["article"].replace("_", " "), a["rank"]) for a in items if not SKIP.match(a["article"])]


tops = {}
for d in days:
    try:
        tops[d] = [(set(theme.words(t)), r, t) for t, r in top(d - dt.timedelta(days=1)) if 1 <= len(theme.words(t)) <= 3]
    except Exception as e:
        print("no data for", d, str(e)[:80])
res = collections.defaultdict(lambda: [0, 0])
ex = collections.Counter()
for ts, name, sym, dev, v in rows:
    d = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date()
    if d not in tops:
        continue
    cw = theme.words(name) | ({sym.lower()} if len(sym) >= 4 else set())
    best = None
    for ws, rank, title in tops[d]:
        if ws and ws <= cw and (best is None or rank < best[0]):
            best = (rank, title)
    grp = "no match" if best is None else "matches a top-100 article" if best[0] <= 100 else "matches a top 101-1000 article"
    res[grp][0] += 1
    res[grp][1] += int(v >= 20)
    if best:
        ex[best[1]] += 1
print(f"\n{'group':34s} {'n':>6s} {'runner':>7s}")
for g in ("no match", "matches a top-100 article", "matches a top 101-1000 article"):
    n, r = res[g]
    if n:
        print(f"{g:34s} {n:6d} {100 * r / n:6.1f}%")
print("most common matched articles:", ex.most_common(8))
