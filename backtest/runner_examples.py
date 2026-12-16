"""Build runner_examples.json: real outcomes for the scorer's calibration block (score.py, SCORE_FEWSHOT=true).
Positives = captured posts whose organic coin copy ran (>= 20 SOL, >= 20 buyers; repeat-launch farm names removed);
negatives = posts that were copied but the copies died (best volume < 1 SOL). Input = the labels CSV from
  post_copies.py --db <copy> --csv labels.csv --exclude-farm 8
Usage: .venv\\Scripts\\python backtest\\runner_examples.py labels.csv [out=runner_examples.json] [k=5]"""
import csv
import json
import random
import re
import sys

src = sys.argv[1]
out = sys.argv[2] if len(sys.argv) > 2 else "runner_examples.json"
k = int(sys.argv[3]) if len(sys.argv) > 3 else 5
random.seed(7)
rows = list(csv.DictReader(open(src, encoding="utf-8")))


def snippet(t):
    t = re.sub(r"\s+", " ", t or "").strip()
    return t[:140]


def usable(r):
    return r["author"] not in ("bot", "") and len(snippet(r["text"])) > 25 and int(r["followers"] or 0) >= 50_000


pos, seen = [], set()
for r in sorted((r for r in rows if r["runner"] == "True" and usable(r)), key=lambda r: -float(r["best_vol"] or 0)):
    key = (r["syms"] or "").split(" ")[0].lower()
    if key in seen:
        continue
    seen.add(key)
    pos.append({"post": snippet(r["text"]), "coin": r["syms"].split(" ")[0], "volume_sol": round(float(r["best_vol"]))})
neg = [{"post": snippet(r["text"]), "coin": (r["syms"] or "").split(" ")[0], "volume_sol": round(float(r["best_vol"] or 0), 1)}
       for r in rows if int(r["copies"]) > 0 and r["runner"] != "True" and float(r["best_vol"] or 0) < 1 and usable(r)]
random.shuffle(neg)
json.dump({"ran": pos[:k], "died": neg[:k], "n_pos": len(pos), "n_neg": len(neg)}, open(out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
print(f"{len(pos)} usable runner posts, {len(neg)} died-copy posts -> {out}")
for tag in ("ran", "died"):
    for e in json.load(open(out, encoding="utf-8"))[tag]:
        print(f"[{tag:4s}] {e['volume_sol']:>5} SOL ${e['coin']:8s} {e['post'][:110]}")
