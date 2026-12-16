"""Daily evidence check: would launching on our captured posts have paid for itself?

Conservative model of OUR launch (one wallet, dev buy <= 0.05 SOL, no wash trading):
  income = 0.30% creator fee x volume, counting volume only when the coin had >= 15 distinct buyers
           (fewer buyers = likely the creator's own wash trading; we count just 10% of it)
  cost   = 0.0052 SOL per launch (median create cost measured from the replay back-test)
Groups: every small-dev-buy coin (base rate) vs the FIRST coin named after one of our captured posts, launched
within 5 min of capture (what this pipeline would do), split by what our pipeline decided about the post.
Coins younger than 2 h are excluded (their volume is not final). Read-only.

Usage: .venv\\Scripts\\python backtest\\economics.py [--hours 24] [--telegram]"""
import argparse
import collections
import json
import os
import re
import sqlite3
import statistics as st
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest.post_copies import STOP, post_words, words  # noqa: E402

FEE, COST, MIN_BUYERS, SMALL_DEV = 0.003, 0.0052, 15, 0.05


PICK_PREFIXES = ("shadow:would-launch", "approved", "launched", "rejected:")   # posts that passed every gate
GO_MIN_PICKS, GO_MIN_COPIED_SHARE = 15, 0.5


def go_no_go(db_path: str) -> str:
    """Decision rule agreed 15 Dec, set BEFORE the results: GO when >= 15 picks (older than 2 h) exist, at least half
    of them got copied by someone, and their combined result is >= 0 SOL. A pick's result = the first coin someone
    launched on that post (stand-in for ours: we'd have been first); a pick nobody copied counts as a failed launch."""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    first = c.execute("SELECT MIN(ts) FROM candidates WHERE " + " OR ".join("decision LIKE ?" for _ in PICK_PREFIXES),
                      [x + "%" for x in PICK_PREFIXES]).fetchone()[0]
    if not first:
        return "GO / NOT YET: NOT YET - no picks yet."
    hours = (time.time() - 2 * 3600 - first) / 3600
    if hours <= 0:
        return "GO / NOT YET: NOT YET - first picks are under 2 h old."
    res = analyse(db_path, hours + 0.6, verdict=False, picks_out=True)
    n, copied, total = res["n"], res["copied"], res["total"]
    ok = n >= GO_MIN_PICKS and copied >= GO_MIN_COPIED_SHARE * n and total >= 0
    why = (f"{n} picks (need {GO_MIN_PICKS}), {copied} copied ({copied / n:.0%}, need {GO_MIN_COPIED_SHARE:.0%}), "
           f"result {total:+.4f} SOL (need >= 0)") if n else "0 picks old enough to judge"
    return f"GO / NOT YET: {'GO' if ok else 'NOT YET'} - {why}"


def analyse(db_path: str, hours: float, verdict: bool = True, picks_out: bool = False):
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    now = time.time()
    t_hi = now - 2 * 3600
    t_lo = t_hi - hours * 3600
    posts = c.execute("SELECT id, ts, decision, score, text, author FROM candidates WHERE source='uxento' AND ts BETWEEN ? AND ? "
                      "ORDER BY ts", (t_lo - 1800, t_hi)).fetchall()
    if not posts:
        return {"n": 0, "copied": 0, "total": 0.0} if picks_out else "No captured posts in the window."
    pw = {p["id"]: post_words(p["text"]) for p in posts}
    df = collections.Counter(w for s in pw.values() for w in s)
    cut = max(3, int(0.003 * len(posts)))
    by_word = collections.defaultdict(list)
    for p in posts:
        for w in pw[p["id"]]:
            if len(w) >= 4 and w not in STOP and df[w] <= cut:
                by_word[w].append(p)
    stats = {r["mint"]: r for r in c.execute(
        "SELECT s.* FROM coin_stats s JOIN coins k USING(mint) WHERE k.ts BETWEEN ? AND ?", (t_lo, t_hi))}
    coins = c.execute("SELECT * FROM coins WHERE ts BETWEEN ? AND ? ORDER BY ts", (t_lo, t_hi)).fetchall()

    def net(co):
        s = stats.get(co["mint"])
        v = 0.0 if not s else min(s["vol_sol"], 5000.0) * (1.0 if s["buyers"] >= MIN_BUYERS else 0.1)
        return FEE * v - COST

    base, first_fast, first_any = [], {}, {}
    taken = set()
    for co in coins:
        sym = (co["symbol"] or "").lower()
        keys = ({sym} if len(sym) >= 4 and sym.isalnum() else set()) | {w for w in words(co["name"]) if len(w) >= 5}
        keys = {k for k in keys if k not in STOP and k in by_word}
        hit = None
        for k in keys:
            for p in by_word[k]:
                if co["ts"] - 1800 <= p["ts"] <= co["ts"] + 120 and (hit is None or p["ts"] < hit["ts"]):
                    hit = p
        if hit is not None and hit["id"] not in taken:
            taken.add(hit["id"])                        # only the first coin per post can be "ours"
            first_any[hit["id"]] = co
            if (co["initial_buy_sol"] or 0) <= SMALL_DEV and co["ts"] - hit["ts"] <= 300:
                first_fast[hit["id"]] = (hit, co)
        if (co["initial_buy_sol"] or 0) <= SMALL_DEV:
            base.append(net(co))

    if picks_out:
        nets = []
        pk = [p for p in posts if t_lo <= p["ts"] and (p["decision"] or "").startswith(PICK_PREFIXES)]
        for p in pk:
            co = first_any.get(p["id"])
            nets.append(net(co) if co is not None else -COST - 0.002)
        return {"n": len(pk), "copied": sum(p["id"] in first_any for p in pk), "total": sum(nets)}

    def line(label, nets):
        if not nets:
            return f"{label}: no data"
        n = len(nets)
        return (f"{label}: n={n}, paid back {sum(x > 0 for x in nets) / n:.0%}, "
                f"mean {st.mean(nets):+.4f} SOL, total {sum(nets):+.3f} SOL")

    out = [f"Back-test, coins created {time.strftime('%d %b %H:%M', time.localtime(t_lo))}"
           f" to {time.strftime('%d %b %H:%M', time.localtime(t_hi))} ({len(posts)} posts, {len(coins)} coins)",
           line("All small-dev-buy coins (base)", base),
           line("1st copy <=5 min of one of our posts", [net(co) for _, co in first_fast.values()])]
    groups = collections.defaultdict(list)
    for p, co in first_fast.values():
        d = (p["decision"] or "pending").split("(")[0]
        sc = None
        if p["score"] and str(p["score"]).startswith("{"):
            sc = json.loads(p["score"]).get("score")
        groups["scored >= 50" if sc is not None and sc >= 50 else "scored < 50" if sc is not None else d].append(net(co))
    for g, nets in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        out.append("  " + line(g, nets))
    # "launch every proven-account post": would that slice alone pay? (in-sample: the list is built from past copies)
    try:
        proven = {h.lower() for h in json.load(open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "proven_accounts.json"), encoding="utf-8"))["accounts"]}
    except Exception:
        proven = set()
    pv = [p for p in posts if t_lo <= p["ts"] and (p["author"] or "").lower() in proven]
    if pv:
        pn = [net(first_any[p["id"]]) if p["id"] in first_any else -COST - 0.002 for p in pv]
        pc = sum(p["id"] in first_any for p in pv)
        # the comparable slice for us: first copy within 5 min with a small dev buy (big-dev-buy copies win for other reasons)
        fs = [net(first_any[p["id"]]) for p in pv if p["id"] in first_any
              and first_any[p["id"]]["ts"] - p["ts"] <= 300 and (first_any[p["id"]]["initial_buy_sol"] or 0) <= SMALL_DEV]
        out.append(f"Proven-account posts: {len(pv)}, {pc} copied ({pc / len(pv):.0%}), any-copy result {sum(pn):+.2f} SOL "
                   f"(top 3 coins {sum(sorted(pn)[-3:]):+.2f}); like ours (<=5 min, small dev buy): "
                   + (f"{len(fs)} coins, {sum(x > 0 for x in fs)} paid back, {sum(fs):+.4f} SOL" if fs else "none")
                   + f"; proven AND picked: {sum(1 for p in pv if (p['decision'] or '').startswith(PICK_PREFIXES))}")
    picks = [p for p in posts if t_lo <= p["ts"] and (p["decision"] or "").startswith(PICK_PREFIXES)]
    if picks:
        copied = sum(1 for p in picks if p["id"] in taken)
        out.append(f"Picks (passed every gate): {len(picks)}, {copied} got copied by someone within 30 min")
        for p in picks[:8]:
            sc = json.loads(p["score"]) if p["score"] and str(p["score"]).startswith("{") else {}
            mine = first_fast.get(p["id"])
            res = f"1st copy ${mine[1]['symbol']} {net(mine[1]):+.4f} SOL" if mine else ("copied (slow/big dev buy)" if p["id"] in taken else "no copy")
            out.append(f"  pick {sc.get('score')} ${sc.get('ticker')}: {res} | {(p['text'] or '')[:50]!r}")
    else:
        out.append("Picks (passed every gate): none in this window")
    if verdict:
        out.append(go_no_go(db_path))
    wins = sorted(((net(co), p, co) for p, co in first_fast.values() if net(co) > 0), key=lambda t: -t[0])[:5]
    for v, p, co in wins:
        out.append(f"  win {v:+.3f} SOL: ${co['symbol']} after {(co['ts'] - p['ts']) / 60:.1f} min, "
                   f"post #{p['id']} ({(p['decision'] or '')[:24]}): {(p['text'] or '')[:60]!r}")
    out.append("Caveats: name matching is fuzzy (some links are wrong); volume is capped at 5000 SOL; "
               "fee model 0.30%; no dev-buy resale profit counted.")
    return "\n".join(out)


def send_telegram(text: str):
    env = {}
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    for ln in open(path, encoding="utf-8-sig"):
        m = re.match(r"\s*([A-Z_]+)\s*=\s*(.*?)\s*(#.*)?$", ln)
        if m:
            env[m.group(1)] = m.group(2)
    tok, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("telegram not configured"); return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:3900]}).encode()
    for attempt in range(2):
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20).read()
            return
        except Exception as e:
            print(f"telegram send failed (try {attempt + 1}): {type(e).__name__}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "meme.db"))
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--telegram", action="store_true")
    a = ap.parse_args()
    report = analyse(a.db, a.hours)
    print(report)
    if a.telegram:
        send_telegram(report)
