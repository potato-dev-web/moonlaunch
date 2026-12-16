import json, sys, statistics as st, re, collections
co = json.load(open(sys.argv[1]))
FEE = 0.003
t0 = min(c["ts"] for c in co.values())
A = [dict(c, mint=m) for m, c in co.items() if c["ts"] < t0 + 3600]   # >= 60 min of follow-up
for c in A:
    c["ext"] = c.get("vol_ext", 0.0)


def pct(xs, ps):
    xs = sorted(xs)
    return [round(xs[min(len(xs) - 1, int(p * len(xs)))], 4) for p in ps]


print("first-hour creates", len(A))
cc = [c["create_cost"] for c in A if c["create_cost"] is not None and 0 <= c["create_cost"] < 0.1]
print("create cost beyond dev buy p10/25/50/75/90:", pct(cc, (.1, .25, .5, .75, .9)), "n", len(cc))
smalldev = [c for c in A if 0 < c["dev"] <= 0.01]
cs = [c["create_cost"] for c in smalldev if c["create_cost"] is not None and 0 <= c["create_cost"] < 0.1]
print("  (dev buy <= 0.01) create cost p25/50/75:", pct(cs, (.25, .5, .75)), "n", len(cs))
print("vol60 p50/75/90/99 :", pct([c["v60"] for c in A], (.5, .75, .9, .99)))
print("ext (non-creator) vol p50/75/90/99:", pct([c["ext"] for c in A], (.5, .75, .9, .99)))
print("buyers(ex creator) p50/75/90/99:", pct([c["buyers"] for c in A], (.5, .75, .9, .99)))
COST = st.median(cs) if cs else 0.02
print(f"\nBreak-even (creator fee only, cost {COST:.4f} + nothing from dev buy): needs ext vol >= {COST/FEE:.1f} SOL")
for name, grp in (("all", A), ("dev<=0.01", smalldev)):
    if not grp:
        continue
    be = sum(1 for c in grp if c["ext"] * FEE >= COST)
    org = sum(1 for c in grp if c["ext"] >= 5 and c["buyers"] >= 20)
    fees = [c["ext"] * FEE for c in grp]
    print(f"  {name:10s} n={len(grp)} breakeven={be/len(grp):.1%}  organic(>=5 SOL & >=20 buyers)={org/len(grp):.1%}"
          f"  creator fee per coin: median {st.median(fees):.5f} mean(capped 50 SOL fee) {st.mean(min(f,50) for f in fees):.4f}"
          f"  trimmed mean (drop top 1%) {st.mean(sorted(fees)[:int(len(fees)*.99)]):.5f}")

# narrative clusters: same normalized symbol or name within 60 min
def norm(s): return re.sub(r"[^a-z0-9]", "", (s or "").lower())
allc = sorted([dict(c, mint=m) for m, c in co.items()], key=lambda c: c["ts"])
groups = collections.defaultdict(list)
for c in allc:
    k = norm(c["sym"])
    if len(k) >= 3:
        groups[k].append(c)
first_better = later = 0
rows = []
for k, g in groups.items():
    g = [c for c in g if c["ts"] - g[0]["ts"] <= 3600]
    if len(g) < 2 or g[0]["ts"] >= t0 + 3600:
        continue
    for i, c in enumerate(g):
        rows.append((i, (c["ts"] - g[0]["ts"]) / 60, c.get("vol_ext", 0.0), c["buyers"]))
print(f"\nticker clusters with >=2 copies in 60 min: {len([1 for k,g in groups.items() if len(g)>=2])}")
by = collections.defaultdict(list)
for i, mins, v, b in rows:
    by["1st" if i == 0 else ("2nd" if i == 1 else "3rd+")].append((v, b, mins))
for k in ("1st", "2nd", "3rd+"):
    xs = by[k]
    if xs:
        print(f"  {k:5s} n={len(xs)} median ext vol {st.median(x[0] for x in xs):.2f}  share organic {sum(1 for x in xs if x[0]>=5 and x[1]>=20)/len(xs):.1%}"
              f"  breakeven {sum(1 for x in xs if x[0]*FEE>=COST)/len(xs):.1%}  median delay {st.median(x[2] for x in xs):.1f} min")
# copies launched after a 'runner' exists in the cluster
after_runner = []
for k, g in groups.items():
    g = [c for c in g if c["ts"] - g[0]["ts"] <= 3600]
    for i, c in enumerate(g):
        prev_runner = any(p.get("vol_ext", 0) >= 20 and p["buyers"] >= 20 and p["ts"] < c["ts"] - 120 for p in g[:i])
        if i > 0:
            after_runner.append((prev_runner, c.get("vol_ext", 0.0), c["buyers"]))
for flag in (True, False):
    xs = [x for x in after_runner if x[0] == flag]
    if xs:
        print(f"  later copy, runner already exists={flag}: n={len(xs)} organic {sum(1 for x in xs if x[1]>=5 and x[2]>=20)/len(xs):.1%} median ext vol {st.median(x[1] for x in xs):.2f}")
# organic runners: how fast is their volume
R = [c for c in A if c["ext"] >= 20 and c["buyers"] >= 20]
if R:
    print(f"\norganic runners n={len(R)}: v5/v60 median {st.median(c['v5']/max(c['v60'],1e-9) for c in R):.2f}, "
          f"peak at min p50 {st.median(c['t_peak'] for c in R)/60:.1f}, dev buy median {st.median(c['dev'] for c in R):.3f} "
          f"(all coins {st.median(c['dev'] for c in A):.3f})")
    print("  dev buy of runners p25/50/75:", pct([c['dev'] for c in R], (.25, .5, .75)))
# dev buy bucket vs outcome
for lo, hi in ((0, 0.01), (0.01, 0.1), (0.1, 1), (1, 100)):
    g = [c for c in A if lo < c["dev"] <= hi]
    if g:
        print(f"  dev buy ({lo},{hi}] n={len(g)} organic {sum(1 for c in g if c['ext']>=5 and c['buyers']>=20)/len(g):.1%}"
              f" breakeven {sum(1 for c in g if c['ext']*FEE>=COST)/len(g):.1%} median ext vol {st.median(c['ext'] for c in g):.2f}")
