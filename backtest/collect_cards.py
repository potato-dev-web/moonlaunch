"""Poll meme.db (read-only) every 60s; print one line per post that reached the approval-card stage since START.
Exits once TARGET posts are collected. Usage: .venv/Scripts/python backtest/collect_cards.py meme.db <start_unix_ts> <target>"""
import json, sqlite3, sys, time

db, start, target = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
CARD = ("launched:%", "rejected:%", "approved%", "error:launch%")
seen = set()
while True:
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        rows = c.execute(
            "SELECT id, author, raw, score, decision FROM candidates WHERE ts >= ? AND ("
            + " OR ".join("decision LIKE ?" for _ in CARD) + ") ORDER BY id", (start, *CARD)).fetchall()
        c.close()
        for r in rows:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            sc = json.loads(r["score"] or "{}")
            url = json.loads(r["raw"] or "{}").get("url")
            e = sc.get("eng") or {}
            print(f"CARD {len(seen)}/{target} #{r['id']} score {sc.get('score')} ${sc.get('ticker')} @{r['author']} "
                  f"likes {e.get('likes')} at {e.get('age_s')}s {url} -> {r['decision']}", flush=True)
        if len(seen) >= target:
            print("DONE: target reached", flush=True)
            break
    except Exception as e:
        print(f"poll error: {type(e).__name__}", flush=True)
    time.sleep(60)
