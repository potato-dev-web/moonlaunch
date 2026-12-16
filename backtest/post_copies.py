"""Back-test: which captured posts were followed by pump.fun coins on the same words, and did those coins run?

Attribution: a coin is linked to the EARLIEST captured post (within 30 min before the coin, or 2 min after, since
our capture lags the post) whose text contains the coin's ticker or a distinctive word of its name.
"Distinctive" = appears in < 0.3% of all captured posts (drops 'the', 'crypto', 'today' ...).
Outcome per coin, from the PumpApi stream stats: break-even (>= 1.7 SOL volume) and runner (>= 20 SOL, >= 20 buyers).

Usage: .venv\\Scripts\\python backtest\\post_copies.py [--db meme.db] [--csv out.csv]
Read-only on the database."""
import argparse
import collections
import csv
import json
import re
import sqlite3

WORD = re.compile(r"[a-z0-9]+")
STOP = {"coin", "token", "pump", "meme", "solana", "official", "the", "and", "for", "with", "memecoin", "fun", "this",
        "that", "just", "from", "have", "your", "about", "will", "what", "they", "when", "here", "more", "like", "https",
        "http", "com", "status", "x", "inu", "ai", "sol", "doge", "cat", "dog", "pepe", "trump", "elon", "musk", "grok",
        "baby", "king", "moon", "based", "real", "time", "first", "world", "life", "best", "love", "good", "money"}
BREAKEVEN, RUN_VOL, RUN_BUYERS = 1.7, 20.0, 20
WIN_BEFORE, WIN_AFTER = 30 * 60, 2 * 60


def words(s):
    return set(w for w in WORD.findall((s or "").lower()) if not w.isdigit())


STRICT = True   # match on the post's own words: quoted-tweet header lines (display name, @handle, '2.7K ·') are dropped,
                # because a coin named after a quoted account's display name is not a copy of THIS post (16 Dec check)


def post_words(text):
    if STRICT:
        import os
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import theme
        text = theme.clean(text)
    return words(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="meme.db")
    ap.add_argument("--csv", default="")
    ap.add_argument("--exclude-farm", type=int, default=0, help="drop coins whose exact name was launched >= N times (backtest/farm.py)")
    a = ap.parse_args()
    c = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row

    posts = c.execute("SELECT id, ts, author, followers, decision, triage, score, text FROM candidates "
                      "WHERE source='uxento' ORDER BY ts").fetchall()
    pw = {p["id"]: post_words(p["text"]) for p in posts}
    df = collections.Counter(w for s in pw.values() for w in s)
    rare_cut = max(3, int(0.003 * len(posts)))
    t_min, t_max = posts[0]["ts"], posts[-1]["ts"]

    stats = {r["mint"]: r for r in c.execute("SELECT * FROM coin_stats")}
    coins = c.execute("SELECT * FROM coins WHERE ts BETWEEN ? AND ? ORDER BY ts", (t_min, t_max + WIN_BEFORE)).fetchall()
    if a.exclude_farm:
        import os, sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import farm
        fn = farm.farm_names(c, a.exclude_farm)
        coins = [co for co in coins if co["name_norm"] not in fn]
        print(f"excluded farm coins (name launched >= {a.exclude_farm}x): {len(fn)} names")

    # index posts by word for speed
    by_word = collections.defaultdict(list)
    for p in posts:
        for w in pw[p["id"]]:
            if len(w) >= 3 and w not in STOP and df[w] <= rare_cut:
                by_word[w].append(p)

    links = collections.defaultdict(list)   # post id -> coins
    n_linked = 0
    for co in coins:
        sym = (co["symbol"] or "").lower()
        keys = set()
        if len(sym) >= 3 and sym.isalnum():
            keys.add(sym)
        keys |= {w for w in words(co["name"]) if len(w) >= 4}
        keys = {k for k in keys if k not in STOP and k in by_word}
        best = None
        for k in keys:
            for p in by_word[k]:
                if co["ts"] - WIN_BEFORE <= p["ts"] <= co["ts"] + WIN_AFTER and (best is None or p["ts"] < best["ts"]):
                    best = p
        if best is not None:
            st = stats.get(co["mint"])
            links[best["id"]].append({
                "sym": co["symbol"], "delay_min": round((co["ts"] - best["ts"]) / 60, 1),
                "vol": st["vol_sol"] if st else None, "buyers": st["buyers"] if st else None,
                "dev_buy": co["initial_buy_sol"]})
            n_linked += 1

    def outcome(cs):
        known = [x for x in cs if x["vol"] is not None]
        be = any(x["vol"] >= BREAKEVEN for x in known)
        run = any(x["vol"] >= RUN_VOL and (x["buyers"] or 0) >= RUN_BUYERS for x in known)
        return be, run, len(known)

    rows = []
    for p in posts:
        cs = links.get(p["id"], [])
        be, run, known = outcome(cs)
        sc = None
        if p["score"] and p["score"].startswith("{"):
            sc = json.loads(p["score"]).get("score")
        tri = None
        if p["triage"] and str(p["triage"]).startswith("{"):
            tri = json.loads(p["triage"]).get("keep")
        rows.append({"id": p["id"], "author": p["author"], "followers": p["followers"] or 0,
                     "decision": (p["decision"] or "").split("(")[0], "triage_keep": tri, "score": sc,
                     "copies": len(cs), "copies_known": known, "breakeven": be, "runner": run,
                     "first_delay_min": min((x["delay_min"] for x in cs), default=None),
                     "best_vol": max((x["vol"] or 0 for x in cs), default=0),
                     "syms": " ".join(sorted({x["sym"] for x in cs}))[:80], "text": (p["text"] or "")[:120]})

    N = len(rows)
    spawn = [r for r in rows if r["copies"]]
    known = [r for r in rows if r["copies_known"]]
    print(f"posts {N}, coins in window {len(coins)}, coins linked to a post {n_linked} ({n_linked/len(coins):.1%})")
    print(f"posts followed by >=1 copy: {len(spawn)} ({len(spawn)/N:.1%}); with stats: {len(known)}; "
          f"break-even copy: {sum(r['breakeven'] for r in rows)}; runner copy: {sum(r['runner'] for r in rows)}")

    def tab(key, rs, top=20):
        g = collections.defaultdict(list)
        for r in rs:
            g[key(r)].append(r)
        out = []
        for k, v in g.items():
            out.append((k, len(v), sum(x["copies"] > 0 for x in v), sum(x["breakeven"] for x in v), sum(x["runner"] for x in v)))
        out.sort(key=lambda t: -t[1])
        print(f"  {'group':34} {'posts':>6} {'copied':>7} {'b-even':>7} {'runner':>7}  runner%")
        for k, n, cp, be, ru in out[:top]:
            print(f"  {str(k)[:34]:34} {n:6} {cp:7} {be:7} {ru:7}  {ru/n:6.1%}")

    print("\nBy pipeline decision:"); tab(lambda r: r["decision"], rows)
    print("\nBy follower band:")
    tab(lambda r: ("<50k" if r["followers"] < 5e4 else "50k-500k" if r["followers"] < 5e5 else "500k-5M" if r["followers"] < 5e6 else ">=5M"), rows)
    sc = [r for r in rows if r["score"] is not None]
    print("\nScored posts by score band:")
    tab(lambda r: f"{(r['score']//10)*10:02d}-{(r['score']//10)*10+9}", sc)
    delays = sorted(r["first_delay_min"] for r in rows if r["runner"])
    if delays:
        print(f"\nRunner posts: first copy after capture (min): median {delays[len(delays)//2]}, "
              f"share already copied BEFORE capture {sum(d < 0 for d in delays)/len(delays):.0%}")
    print("\nRunner posts (most recent 40):")
    for r in [r for r in rows if r["runner"]][-40:]:
        print(f"  #{r['id']} @{r['author']} {r['followers']} {r['decision']} score={r['score']} "
              f"copies={r['copies']} first={r['first_delay_min']}m best={r['best_vol']:.0f} [{r['syms']}] {r['text'][:70]!r}")
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)


if __name__ == "__main__":
    main()
