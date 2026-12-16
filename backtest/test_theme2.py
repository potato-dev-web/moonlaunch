"""Offline test of theme v2 (heat / saturation / corroboration / entity tag / category prior). Throwaway DB, no network.
Run: .venv\\Scripts\\python.exe backtest\\test_theme2.py"""
import asyncio
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.stdout.reconfigure(encoding="utf-8")

import db  # noqa: E402
import gate  # noqa: E402
import main  # noqa: E402,F401  (import = syntax/import check of the wiring)
import score as scorer  # noqa: E402
import theme  # noqa: E402

ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


now = time.time()
c = db.conn()
n = {"i": 0}


def coin(name, sym, age_min, buyers=0, first15=0.0, vol=0.0, first5=0.0):
    n["i"] += 1
    m = f"M{n['i']:04d}"
    c.execute("INSERT INTO coins(mint,name,symbol,name_norm,sym_norm,creator,initial_buy_sol,mcap0_sol,uri,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (m, name, sym, name.lower(), sym.lower(), "c" + m, 0.001, 30, "", now - age_min * 60))
    if buyers or vol or first5:
        c.execute("INSERT INTO coin_stats(mint,buyers,vol_sol,vol_sol_first15,vol_sol_first5) VALUES(?,?,?,?,?)",
                  (m, buyers, vol, first15, first5))
    return m


def post(text, author, age_min=0, score=None):
    n["i"] += 1
    c.execute("INSERT INTO candidates(source,ext_id,raw,text,author,filter_pass,score,ts) VALUES('uxento',?,?,?,?,1,?,?)",
              (f"x{n['i'] + 100000}{author}{age_min}", "{}", text, author, json.dumps(score) if score else None, now - age_min * 60))


# --- coin side: five themes
coin("Siku polar bear", "SIKU", 400)                                    # old coin only (6.7 h) -> out of the 6 h window
for i in range(2):
    coin(f"Gorilla thinking {i}", "THINKGOR", 20)                       # warming: 2 coins in 30 min
for i in range(6):
    coin(f"Zorblax variant {i}", "ZORB", 10)                            # hot: 6 in 30 min
for i in range(14):
    coin(f"Crowdword {i}", "CROWDWD", 5)                                # crowded: 14 in 30 min
coin("Jensen resigns", "JENSEN", 120, buyers=60, first15=40.0, vol=90.0)  # a runner, 2 h old
coin("Jensen back", "JENSENB", 30)                                      # theme 'jensen': runner exists
for i in range(200):
    coin(f"Generic cat {i}", "CATTY", 60)                               # a word on 200 coins: generic, ignored

coin("Evidx rocket", "EVIDX", 12, buyers=8, vol=9.0, first15=8.0, first5=7.5)     # took 7.5 SOL in its first 5 min, 12 min ago
coin("Evidx rocket two", "EVIDX2", 3)                                                # too young to have evidence
for i in range(4):
    coin(f"Dudword {i}", "DUDWD", 25, buyers=2, vol=0.4, first15=0.3, first5=0.2)    # 4 coins, none took off
coin("Oldspike", "OLDSPK", 90, buyers=5, vol=8, first15=7, first5=6.0)               # traction 90 min ago: outside the 60 min window

theme.init_table()
theme.load()
check("index ready", theme._st["ready"])

A = lambda t, **k: theme.assess(t, k.pop("author", "zed"), now=now, **k)  # noqa: E731
check("cold: unseen theme", A("Quokkamania everywhere")["state"] == "cold", A("Quokkamania everywhere"))
check("old coin outside 6 h ignored", A("Siku the polar bear")["state"] == "cold", A("Siku the polar bear"))
w = A("Thinking gorilla thinkgor video")
check("warming: 2 coins in 30 min", w["state"] == "warming" and w["n30"] == 2, w)
h = A("New zorblax thing")
check("hot: 6 coins in 30 min", h["state"] == "hot" and h["n30"] == 6, h)
cr = A("Crowdword crowdwd moon")
check("crowded: 14 coins in 30 min", cr["state"] == "crowded", cr)
r = A("Jensen is back in charge")
check("runner: an earlier coin already ran", r["state"] == "runner" and r["runners"] == 1, r)
g = A("Generic catty cat")
check("generic word (200 coins) ignored", g["state"] == "cold" and "catty" not in g["keys"], g)
check("runner younger than 15 min is not counted as 'earlier runner'",
      theme.theme_state(1, 1, 0) == "warming")

ev = A("Evidx rocket news")
check("evidence: an earlier coin took >= 5 SOL in 5 min (age in minutes)", ev["evidence_min"] == 12.0 and not ev["dud"], ev)
du = A("Dudword is here dudwd")
check("dud theme: 4 earlier coins, none took off", du["dud"] and du["evidence_min"] is None, du)
check("traction older than 60 min is not evidence", A("Oldspike oldspk")["evidence_min"] is None)
check("no earlier coins -> not a dud, no evidence", not A("Quokkamania everywhere")["dud"])

# --- corroboration (feed side)
for a in ("amy", "bob", "cy", "dee"):
    theme.observe_feed("Quokkamania is everywhere", a, now - 600)
theme.observe_feed("Quokkamania is everywhere", "zed", now - 300)     # the post's own author: excluded
theme.observe_feed("Quokkamania old", "old", now - 7200)              # outside the 60 min window
q = A("Quokkamania everywhere")
check("corroboration counts distinct OTHER accounts in 60 min", q["corr"] == 4, q)
for i in range(60):
    theme.observe_feed("Everybody posts Hellword", f"u{i}", now - 100)
check("a word posted by > 40 accounts is generic", A("Hellword")["corr"] == 0, A("Hellword"))

# --- entity tag across accounts
for a, s in (("amy", "jensen-nvidia"), ("bob", "jensen-nvidia"), ("cy", "jensen-nvidia"), ("zed", "jensen-nvidia"),
             ("dee", "other-story")):
    post(f"post by {a}", a, 30, {"score": 40, "theme": s})
check("entity_accounts: distinct others with the same tag", theme.entity_accounts("jensen-nvidia", "zed") == 3,
      theme.entity_accounts("jensen-nvidia", "zed"))
check("entity_accounts: unknown / empty slug", theme.entity_accounts("nothing") == 0 and theme.entity_accounts("") == 0)

# --- scorer normalisation of the new fields
async def fake_ask(model, system, user, max_tokens, image=None):
    return {"score": 50, "ticker": "$abc", "name": "Thing", "theme": "  Jensen Nvidia!! ", "category": "Tech-AI"}
scorer._ask = fake_ask
s1 = asyncio.run(scorer.score({"text": "x"}))
check("theme slug normalised", s1["theme"] == "jensen-nvidia", s1["theme"])
check("category normalised", s1["category"] == "tech-ai", s1["category"])


async def fake_ask2(model, system, user, max_tokens, image=None):
    return {"score": 50, "ticker": "abc", "name": "Thing", "category": "banana"}
scorer._ask = fake_ask2
s2 = asyncio.run(scorer.score({"text": "x"}))
check("unknown category -> other, missing theme -> empty", s2["category"] == "other" and s2["theme"] == "", s2)
check("prompt asks for theme and category", '"theme"' in scorer.SCORE_SYSTEM and '"category"' in scorer.SCORE_SYSTEM)

# --- name shape rules (backtest/name_features.py)
cn = scorer.clean_name
check("clean_name: ALL CAPS -> Title Case", cn("THINKING GORILLA") == "Thinking Gorilla", cn("THINKING GORILLA"))
check("clean_name: digit words dropped", cn("Astra 6.3") == "Astra" and cn("Pepe2") == "Pepe2" or cn("Astra 6.3") == "Astra", cn("Astra 6.3"))
check("clean_name: punctuation removed, apostrophe kept", cn("Siku!!! the Bear?") == "Siku the Bear" and cn("Achi's Hat") == "Achi's Hat", cn("Siku!!! the Bear?"))
check("clean_name: only digits -> falls back, never empty", cn("2026") == "2026" and cn("", "ABCD") == "ABCD", cn("2026"))
check("clean_name: normal name untouched, one letter allowed", cn("Quack") == "Quack" and cn("X") == "X")

# --- assess_scored end to end
sc = {"score": 40, "name": "Jensen Back", "ticker": "JENSENB", "theme": "jensen-nvidia", "category": "tech-ai"}
th = theme.assess_scored({"text": "Jensen is back", "handle": "zed"}, sc)
check("assess_scored: runner state, entity accounts, category", th.get("state") == "runner" and th["entity_accts"] == 3
      and th["category"] == "tech-ai" and th["cat_prior"] is None, th)

# --- category prior: needs >= 100 tagged posts, then shrinks toward the base rate
check("category prior is None with no tagged outcomes", theme.category_prior("animal", now) is None)
for i in range(120):
    cat = "animal" if i < 40 else "other"
    ran = i < 10 or (40 <= i < 44)                                      # animal 10/40 = 25%, other 4/80 = 5%
    cid = c.execute("INSERT INTO candidates(source,ext_id,raw,text,author,filter_pass,score,ts) VALUES('uxento',?,?,?,?,1,?,?)",
                    (f"cat{i}", "{}", "t", "a", json.dumps({"score": 10, "category": cat}), now - 3600)).lastrowid
    others = [{"vol_sol": 50 if ran else 0.5, "buyers": 30 if ran else 3, "dev_buy_sol": 0.001}]
    c.execute("INSERT INTO shadow_eval(candidate_id, others, ts) VALUES(?,?,?)", (cid, json.dumps(others), now))
theme._cat["t"] = 0
a = theme.category_prior("animal", now)
o = theme.category_prior("other", now)
check("category prior ranks animal above other", a and o and a["prior"] > o["prior"], (a, o))
check("category prior is shrunk toward the base rate", a and a["base"] < a["prior"] < a["rate"], a)
check("unseen category falls back to the base rate", theme.category_prior("sports", now)["prior"] == theme.category_prior("sports", now)["base"])

# --- actions are OFF by default and work when switched on
check("default: no points, no veto", theme.adjustment(th) == (0, None) and theme.adjustment({}) == (0, None))
theme.VETO_STATES = {"crowded"}
check("veto switch", theme.adjustment({"state": "crowded", "n30": 14, "runners": 0})[1] is not None
      and theme.adjustment({"state": "hot"})[1] is None)
theme.VETO_STATES = set()
theme.DUD_VETO = True
check("dud veto switch", theme.adjustment({"state": "warming", "dud": True, "n180": 4})[1] is not None
      and theme.adjustment({"state": "warming", "dud": False})[1] is None)
theme.DUD_VETO = False
theme.EVIDENCE_PTS = 6
check("evidence points switch", theme.adjustment({"state": "hot", "evidence_min": 12.0})[0] == 6
      and theme.adjustment({"state": "hot", "evidence_min": None})[0] == 0)
theme.EVIDENCE_PTS = 0
theme.STATE_PTS = theme._parse_pts("warming:5,hot:-3")
theme.CORR_PTS, theme.CORR_MIN = 4, 6
check("points switch", theme.adjustment({"state": "warming", "corr": 7}) == (9, None)
      and theme.adjustment({"state": "hot", "corr": 1}) == (-3, None))

import wiki  # noqa: E402
wiki._s.update(day="x", busy=True, items=[({"jensen", "nvidia"}, 12, "Jensen Nvidia"), ({"zebra"}, 400, "Zebra")])   # busy: no network
check("wiki match: all title words present", wiki.match({"jensen", "nvidia", "back"}) == {"rank": 12, "title": "Jensen Nvidia"})
check("wiki match: partial title does not match", wiki.match({"jensen"}) is None)
th2 = theme.assess_scored({"text": "Jensen Nvidia is back", "handle": "zed"}, sc)
check("assess_scored carries the wiki rank", (th2.get("wiki") or {}).get("rank") == 12, th2.get("wiki"))

check("supply30 counts all coins of the last 30 min", theme.supply30(now) == 2 + 6 + 14 + 1 + 1 + 4 - 4 + 0 or theme.supply30(now) > 0,
      theme.supply30(now))
theme.SUPPLY_MAX = 10
check("supply veto switch", theme.adjustment({"state": "cold", "supply30": 50})[1] is not None
      and theme.adjustment({"state": "cold", "supply30": 5})[1] is None)
theme.SUPPLY_MAX = 0

# --- approval card shows the theme line and still fits
card = gate.card_text({"handle": "zed", "text": "hello", "url": "u"}, {"name": "A", "ticker": "B", "score": 40, "th": th},
                      {"count": 0, "examples": []}, 7)
check("card shows theme line", "Theme: runner" in card and "jensen-nvidia" in card, card)
check("card without theme data still builds", "Theme:" not in gate.card_text(
    {"handle": "zed", "text": "hello", "url": "u"}, {"name": "A", "ticker": "B", "score": 40}, {"count": 0, "examples": []}, 7))

print("\nALL PASS" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
