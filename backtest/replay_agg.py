"""Stream PumpApi replay hours (free: https://replay.pumpapi.io/YYYY/MM/DD/HH.jsonl.zst) -> per-mint aggregates for pump.fun coins.
Usage (Git Bash, ~0.7 GB per hour downloaded):
  (curl -s URL_HOUR1; curl -s URL_HOUR2) | .venv/Scripts/python backtest/replay_agg.py out.json
  .venv/Scripts/python backtest/analyze.py out.json"""
import io, json, sys, time
import zstandard

out_path = sys.argv[1]
coins = {}
SOL = "So11111111111111111111111111111111111111112"
compact = open(out_path + ".events.jsonl", "w")
n = 0
t0 = time.time()
dctx = zstandard.ZstdDecompressor()
reader = dctx.stream_reader(sys.stdin.buffer, read_across_frames=True)
txt = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")


def f(x):
    try:
        return float(x)
    except Exception:
        return 0.0


for line in txt:
    n += 1
    if '"pool": "pump"' not in line and '"pool":"pump"' not in line:
        continue
    try:
        d = json.loads(line)
    except Exception:
        continue
    if d.get("pool") != "pump":
        continue
    a = d.get("action")
    mint = d.get("mint")
    ts = (d.get("timestamp") or 0) / 1000
    if a == "create":
        signer = d.get("txSigner")
        pre = (d.get("preBalances") or {}).get(signer, {}).get("sol")
        post = (d.get("postBalances") or {}).get(signer, {}).get("sol")
        dev = f(d.get("quoteAmount"))
        cost = (pre - post - dev) if pre is not None and post is not None else None
        coins[mint] = {"ts": ts, "name": d.get("name"), "sym": d.get("symbol"), "creator": signer, "dev": dev,
                       "mcap0": f(d.get("marketCapSol")), "create_cost": cost, "prio": d.get("priorityFee"),
                       "mayhem": d.get("mayhemMode"), "vol": 0.0, "v5": 0.0, "v15": 0.0, "v60": 0.0,
                       "buyers": set(), "b15": set(), "peak": f(d.get("marketCapSol")), "t_peak": 0.0,
                       "last": f(d.get("marketCapSol")), "dev_sold": 0.0, "trades": 0, "migrated": False,
                       "fees_dist": 0.0, "qm": d.get("quoteMint")}
        compact.write(json.dumps([ts, "c", mint, signer, dev, d.get("marketCapSol"), d.get("name"), d.get("symbol")]) + "\n")
    elif a in ("buy", "sell") and mint in coins:
        if d.get("quoteMint") != SOL:
            continue
        c = coins[mint]
        compact.write(json.dumps([ts, a[0], mint, d.get("txSigner"), d.get("quoteAmount"), d.get("marketCapSol")]) + "\n")
        if d.get("txSigner") != c["creator"]:
            c["vol_ext"] = c.get("vol_ext", 0.0) + f(d.get("quoteAmount"))
        age = ts - c["ts"]
        q = f(d.get("quoteAmount"))
        c["trades"] += 1
        c["vol"] += q
        if age <= 300: c["v5"] += q
        if age <= 900: c["v15"] += q
        if age <= 3600: c["v60"] += q
        m = f(d.get("marketCapSol"))
        if m:
            c["last"] = m
            if m > c["peak"]:
                c["peak"], c["t_peak"] = m, age
        if a == "buy":
            c["buyers"].add(d.get("txSigner"))
            if age <= 900: c["b15"].add(d.get("txSigner"))
        elif d.get("txSigner") == c["creator"]:
            c["dev_sold"] += q
    elif a == "migrate" and mint in coins:
        coins[mint]["migrated"] = True
    elif a == "distributeFees" and mint in coins:
        coins[mint]["fees_dist"] += sum(f(r.get("amount")) for r in (d.get("recipients") or {}).values())
    elif a not in ("buy", "sell", "create", "migrate", "distributeFees") and mint in coins:
        coins[mint].setdefault("other", {}).setdefault(a, 0)
        coins[mint]["other"][a] += 1

compact.close()
for c in coins.values():
    c["buyers"].discard(c["creator"]); c["b15"].discard(c["creator"])
    c["buyers"] = len(c["buyers"]); c["b15"] = len(c["b15"])
json.dump(coins, open(out_path, "w"))
print(f"lines {n}, pump creates {len(coins)}, {time.time()-t0:.0f}s", file=sys.stderr)
