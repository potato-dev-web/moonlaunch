"""Summarise backtest/haiku_vs_sonnet.json: how far Haiku's scores agree with Sonnet's on the same posts."""
import json
import os
import statistics as st

R = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "haiku_vs_sonnet.json"), encoding="utf-8"))


def num(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def ranks(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def spearman(a, b):
    ra, rb = ranks(a), ranks(b)
    ma, mb = st.mean(ra), st.mean(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    return cov / ((sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5)


ok = [r for r in R if r["haiku"] and num(r["haiku"].get("score")) is not None]
print(f"posts {len(R)}, Haiku usable answers {len(ok)} ({len(ok)/len(R):.0%}), "
      f"errors {sum(1 for r in R if r['error'])}, unparseable {len(R) - len(ok) - sum(1 for r in R if r['error'])}")
s = [r["sonnet"]["score"] for r in ok]
h = [num(r["haiku"]["score"]) for r in ok]
d = [b - a for a, b in zip(s, h)]
print(f"mean score  Sonnet {st.mean(s):.1f}  Haiku {st.mean(h):.1f}  (Haiku - Sonnet: mean {st.mean(d):+.1f}, "
      f"median {st.median(d):+.0f})")
print(f"spread (stdev)  Sonnet {st.pstdev(s):.1f}  Haiku {st.pstdev(h):.1f}")
print(f"rank agreement (Spearman): {spearman(s, h):.2f}   (1 = same order, 0 = unrelated)")
print(f"within +-10 points: {sum(abs(x) <= 10 for x in d)/len(d):.0%}   within +-20: {sum(abs(x) <= 20 for x in d)/len(d):.0%}")
for k in (10, 20):
    ts = set(sorted(range(len(ok)), key=lambda i: -s[i])[:k])
    th = set(sorted(range(len(ok)), key=lambda i: -h[i])[:k])
    print(f"top-{k} overlap: {len(ts & th)}/{k}")
for t in (30, 40, 50, 60, 75):
    a = sum(x >= t for x in s); b = sum(x >= t for x in h); both = sum(x >= t and y >= t for x, y in zip(s, h))
    print(f"score >= {t}: Sonnet {a}, Haiku {b}, both {both}")
for key in ("mascot", "ticker_fit", "virality", "legs", "timing"):
    pairs = [(num(r["sonnet"].get(key)), num(r["haiku"].get(key))) for r in ok]
    pairs = [p for p in pairs if None not in p]
    if len(pairs) > 5:
        print(f"  sub-score {key:10} Spearman {spearman([p[0] for p in pairs], [p[1] for p in pairs]):.2f}")
same_t = sum(1 for r in ok if str(r["haiku"].get("ticker", "")).upper().lstrip("$")[:6] == r["sonnet"].get("ticker"))
print(f"same ticker: {same_t}/{len(ok)}")
print(f"Haiku seconds per call: median {st.median(r['haiku_s'] for r in ok):.1f}")
print("\nSonnet's top 8 and Haiku's view:")
for i in sorted(range(len(ok)), key=lambda i: -s[i])[:8]:
    r = ok[i]
    print(f"  S{s[i]:3} H{h[i]:3}  ${r['sonnet'].get('ticker')}/${r['haiku'].get('ticker')}  @{r['author']}: {r['text'][:70]!r}")
print("\nHaiku's top 8 and Sonnet's view:")
for i in sorted(range(len(ok)), key=lambda i: -h[i])[:8]:
    r = ok[i]
    print(f"  H{h[i]:3} S{s[i]:3}  ${r['haiku'].get('ticker')}  @{r['author']}: {r['text'][:70]!r}")
print("\nBiggest disagreements:")
for i in sorted(range(len(ok)), key=lambda i: -abs(d[i]))[:8]:
    r = ok[i]
    print(f"  S{s[i]:3} H{h[i]:3}  @{r['author']}: {r['text'][:70]!r}\n      Sonnet: {str(r['sonnet'].get('reason'))[:110]}\n"
          f"      Haiku:  {str(r['haiku'].get('reason'))[:110]}")
print("\nName quality sample (Sonnet vs Haiku):")
for i in sorted(range(len(ok)), key=lambda i: -s[i])[:6]:
    r = ok[i]
    print(f"  {r['sonnet'].get('name')} (${r['sonnet'].get('ticker')})  vs  {r['haiku'].get('name')} (${r['haiku'].get('ticker')})")
