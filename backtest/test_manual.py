"""Manual lane (paste an X link -> card -> launch). Throwaway DB; scorer, card and launch are mocked. One REAL read of
X's public embed endpoint at the end. Run: .venv\\Scripts\\python.exe backtest\\test_manual.py"""
import asyncio, os, sys, tempfile, time, sqlite3
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.stdout.reconfigure(encoding="utf-8")
import config, db, gate, launch, main, manual, tg_bot
import score as scorer
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n + (f" [{x}]" if x and not c else ""))

# ---- parsing ----
f = manual.find_post_id
check("finds x.com link", f("look https://x.com/elonmusk/status/1868084413090705851?s=20") == "1868084413090705851")
check("finds twitter.com / mobile / i/web links", f("https://twitter.com/a_b/status/12345678901") == "12345678901"
      and f("https://mobile.twitter.com/a/status/12345678901") == "12345678901" and f("https://x.com/i/web/status/12345678901") == "12345678901")
check("ignores other links and plain text", f("https://example.com/status/123456789") is None and f("hello") is None and f(None) is None)
j = {"user": {"screen_name": "Foo", "name": "Foo Bar", "is_blue_verified": True}, "text": "hello &amp; bye https://t.co/abc123",
     "favorite_count": 120, "conversation_count": 7, "mediaDetails": [{"type": "photo", "media_url_https": "https://pbs.twimg.com/media/x.jpg"},
     {"type": "video", "media_url_https": "https://pbs.twimg.com/ext_tw_video_thumb/y.jpg"}],
     "quoted_tweet": {"text": "orig https://t.co/zz", "user": {"screen_name": "Orig"}}}
p = manual.parse_tweet(j, "2133259902584049682")
check("parse: text cleaned, quote appended, media + video flag, source manual, no follower claim",
      p["text"].startswith("hello & bye") and "[quoting @Orig: orig]" in p["text"] and p["media"][0].endswith("x.jpg") and p["has_video"]
      and p["source"] == "manual" and p["followers"] == 0 and p["handle"] == "Foo" and p["kind"] == "quote", p)
check("parse: junk returns None", manual.parse_tweet({}, "1") is None and manual.parse_tweet(None, "1") is None)
check("scorer prompt does not invent a follower count for manual posts", "unknown" in scorer._post_block(p) and "0 followers" not in scorer._post_block(p))

# ---- pipeline wiring ----
alerts, cards, launched = [], [], []
async def fake_alert(m): alerts.append(m)
tg_bot.alert = fake_alert
offers = []
async def fake_offer(text, tid): offers.append((text, tid)); alerts.append(text)
tg_bot.offer_force = fake_offer
tg_bot.reject_all_pending = lambda: None
tg_bot.enabled = lambda: True
asks = []
async def fake_ask(cid, caption, photo, timeout=60, alt_photo=None): asks.append(alt_photo); cards.append((cid, caption, timeout)); return fake_ask.out
fake_ask.out = "approved"
tg_bot.ask = fake_ask
async def fake_fetch(i): return dict(p, id=i, url=f"https://x.com/Foo/status/{i}")
manual.fetch_post = fake_fetch
async def nofetch(p): return None
scorer.fetch_image = nofetch
SC = {"score": 12, "name": "Fox Say", "ticker": "FOXSAY", "description": "d", "narrative": "n", "image_use": "generate", "emoji": "x"}
async def fake_score(p, model=None, image=None): return dict(SC)
scorer.score = fake_score
async def fake_run(p, sc, rc, cid, photo=None): launched.append((cid, p.get("_dev"), sc["name"], photo)); return "launched:dry-run"
launch.run = fake_run
launch.prefetch_uri = lambda *a, **k: None
launch.art.coin_image = lambda sc: "x.png"
import art; art.coin_image = lambda sc: "x.png"
config.PINATA_JWT = "x"

def last_decision():
    return db.conn().execute("SELECT decision FROM candidates ORDER BY id DESC LIMIT 1").fetchone()[0]

async def go():
    config.MODE, config.DRY_RUN = "approve", True
    await main.process_manual("100000000000000001")
    check("low-score post (12) still gets a card and launches on approve (your tap is the filter)",
          len(cards) == 1 and launched and launched[0][2] == "Fox Say" and last_decision() == "launched:dry-run", (cards, launched, last_decision()))
    check("card is marked MANUAL, has the dev-buy line, and a 120 s timer", cards[0][1].startswith("MANUAL (your link)") and "Dev buy" in cards[0][1].split("\n")[1] and cards[0][2] == 120, cards[0][1][:120])
    check("launch used the dev buy fixed at decide time", launched[0][1] is not None)

    SC["name"], SC["ticker"] = "Other Coin", "OTHER"
    fake_ask.out = "rejected"; launched.clear(); cards.clear()
    await main.process_manual("100000000000000002")
    check("reject: card sent, nothing launched", len(cards) == 1 and not launched and last_decision().startswith("rejected"), last_decision())

    SC["name"], SC["ticker"] = "Third Coin", "THIRD"
    fake_ask.out = "approved"; launched.clear(); cards.clear(); config.MODE = "auto"
    await main.process_manual("100000000000000003")
    check("auto mode: a manual post STILL waits for your tap", len(cards) == 1 and len(launched) == 1)

    config.MODE = "shadow"; launched.clear(); cards.clear(); alerts.clear(); SC["name"], SC["ticker"] = "Fourth", "FOURTH"
    await main.process_manual("100000000000000004")
    check("shadow mode: no card, no launch, you are told to /live", not cards and not launched and alerts and "/live" in alerts[-1], alerts)

    config.MODE = "approve"; alerts.clear(); launched.clear(); cards.clear()
    db.conn().execute("INSERT INTO launches(candidate_id,mint,name,ticker,dev_buy_sol,tx_sigs,dry_run,ts) VALUES(1,'m','Fox Say','FOXSAY',0,'[]',1,?)", (time.time(),))
    SC["name"], SC["ticker"] = "Fox Say", "FOXSAY"
    await main.process_manual("100000000000000005")
    check("duplicate of a coin launched in the last 24 h is blocked, with a message", not cards and not launched and alerts and "already-launched" in alerts[-1], alerts)

    # did anyone launch it first? (kept for manual posts)
    SC["name"], SC["ticker"] = "Rabbit Hat", "RABBIT"
    db.add_coin("COPYMINT1", "Rabbit Hat Coin", "RABBIT", "someone", 0.5, 30.0, "u")
    launched.clear(); cards.clear(); alerts.clear()
    await main.process_manual("100000000000000008")
    check("manual: a copy launched in the last hour blocks it, and you are told who and how to override",
          not cards and not launched and alerts and "Already out" in alerts[-1] and "RABBIT" in alerts[-1], alerts)
    check("blocked post offers Force/Cancel buttons for that post", offers and offers[-1][1] == "100000000000000008", offers)
    await main.process_manual("100000000000000009", force=True)
    check("manual with force: card is sent and it launches", len(cards) == 1 and len(launched) == 1, (cards, launched))
    db.conn().execute("UPDATE coins SET ts=? WHERE mint='COPYMINT1'", (time.time() - 7200,))
    launched.clear(); cards.clear(); alerts.clear(); SC["name"], SC["ticker"] = "Rabbit Hat Two", "RABBIT"
    db.conn().execute("DELETE FROM launches")
    await main.process_manual("100000000000000010")
    check("a copy older than an hour does not block", len(cards) == 1 and len(launched) == 1, (alerts, cards))

    # a shared THEME word is not a copy (the Christmas bun vs Santa-hat coins case)
    launched.clear(); cards.clear(); alerts.clear()
    db.add_coin("XMAS1", "Christmas Santa Hat", "SANTA", "x", 0.5, 30.0, "u")
    db.add_coin("XMAS2", "Christmas Dog", "XDOG", "x", 0.5, 30.0, "u")
    db.conn().execute("INSERT OR REPLACE INTO coin_stats(mint, vol_sol, buyers) VALUES('XMAS1', 130, 90)")
    SC["name"], SC["ticker"] = "Christmas Bun", "CBUN"
    await main.process_manual("100000000000000011")
    check("a coin that only shares 'christmas' (even a running one) does NOT block a Christmas Bun", len(cards) == 1 and len(launched) == 1, (alerts, cards))
    launched.clear(); cards.clear(); alerts.clear()
    db.add_coin("XMAS3", "Christmas Bun", "XMASB", "x", 0.5, 30.0, "u")
    SC["name"], SC["ticker"] = "Christmas Bun", "CBUN"
    db.conn().execute("DELETE FROM launches")
    await main.process_manual("100000000000000012")
    check("the same NAME still blocks", not cards and alerts and "XMASB" in alerts[-1], alerts)
    db.add_coin("XMAS4", "Santa Hat Christmas Gift", "GIFTZ", "x", 0.5, 30.0, "u")
    SC["name"], SC["ticker"] = "Christmas Santa Gift", "XGIFT"
    launched.clear(); cards.clear(); alerts.clear()
    await main.process_manual("100000000000000013")
    check("two or more shared distinctive words (christmas + santa/gift) still block", not cards and alerts, alerts)

    # --- picture choice: the scorer picked a mascot, the post has its own picture ---
    from PIL import Image as _I
    frame = os.path.join(tempfile.mkdtemp(), "frame.jpg"); _I.new("RGB", (300, 130), (200, 50, 50)).save(frame)
    import score as _score
    _score.CLI_CWD = os.path.dirname(frame)
    async def fetch_frame(p): return "frame.jpg"
    scorer.fetch_image = fetch_frame
    scorer.drop_image = lambda n: None
    launched.clear(); cards.clear(); alerts.clear(); asks.clear(); db.conn().execute("DELETE FROM launches")
    SC["name"], SC["ticker"] = "Glare Gif", "GLARE"
    fake_ask.out = "approved"
    await main.process_manual("100000000000000021")
    check("card offers the post picture as a choice when the scorer chose a mascot", asks and asks[-1] and os.path.exists(asks[-1]), asks)
    check("normal Approve keeps the card (mascot) picture", launched and launched[-1][3] != asks[-1], launched)
    launched.clear(); cards.clear(); asks.clear(); db.conn().execute("DELETE FROM launches")
    SC["name"], SC["ticker"] = "Glare Gif Two", "GLARE2"
    fake_ask.out = "approved_alt"
    await main.process_manual("100000000000000022")
    check("'Approve with POST picture' launches with the post's own picture", launched and launched[-1][3] == asks[-1], (launched, asks))
    # --- custom picture sent with the link beats everything ---
    mine = os.path.join(tempfile.mkdtemp(), "mine.jpg"); _I.new("RGB", (400, 400), (20, 200, 20)).save(mine)
    launched.clear(); cards.clear(); asks.clear(); db.conn().execute("DELETE FROM launches")
    SC["name"], SC["ticker"] = "Mine Coin", "MINEC"
    fake_ask.out = "approved"
    await main.process_manual("100000000000000023", image=mine)
    check("custom picture: card says YOUR picture, and no second picture is offered", cards and "YOUR picture" in cards[-1][1] and asks[-1] is None and launched, (cards, asks))
    scorer.fetch_image = nofetch

    # caps still apply under the lock
    db.conn().execute("DELETE FROM launches"); alerts.clear(); launched.clear(); cards.clear(); SC["name"], SC["ticker"] = "Capped", "CAPPED"
    config.MAX_LAUNCHES_PER_DAY = 0
    async def fake_check_kill(): return False
    await main.process_manual("100000000000000006")
    check("daily cap still blocks a manual post", not launched and (not cards) and alerts and "max-launches" in alerts[-1], alerts)
    config.MAX_LAUNCHES_PER_DAY = 5

    # unreadable post
    async def none_fetch(i): return None
    manual.fetch_post = none_fetch; alerts.clear()
    await main.process_manual("100000000000000007")
    check("unreadable post: you are told, nothing crashes", alerts and "Could not read" in alerts[-1], alerts)

    # telegram side
    class Msg:
        def __init__(s, t): s.text = t
        async def reply_text(s, t, **k): replies.append(t)
    class Upd:
        def __init__(s, t): s.message = Msg(t)
    replies, ran, imgs = [], [], []
    tg_bot._ok = lambda u: True
    release = asyncio.Event()
    async def h(tid, force=False, image=None):
        ran.append((tid, force)); imgs.append(image); await release.wait()
    tg_bot.manual_handler = h
    await tg_bot.on_text(Upd("check https://x.com/a/status/123456789012"), None); await asyncio.sleep(0.05)
    check("telegram: a pasted link starts the manual lane", ran == [("123456789012", False)] and "Got it" in replies[-1], (ran, replies))
    await tg_bot.on_text(Upd("https://x.com/a/status/123456789012"), None)
    check("telegram: the same link while it is still being worked on is not run twice", len(ran) == 1 and "Already" in replies[-1] and "force" in replies[-1])
    await tg_bot.on_text(Upd("force https://x.com/a/status/123456789012"), None); await asyncio.sleep(0.05)
    check("telegram: the same link WITH 'force' is not blocked as a duplicate", ran[-1] == ("123456789012", True), ran)
    await tg_bot.on_text(Upd("force"), None); await asyncio.sleep(0.05)
    check("telegram: a bare 'force' re-runs the last pasted post with force", ran[-1] == ("123456789012", True) and len(ran) == 3, ran)
    release.set(); await asyncio.sleep(0.1)
    check("telegram: finished runs free the post for a normal re-paste", "123456789012" not in tg_bot._manual_seen)
    # buttons: Force / Cancel
    class CQ:
        def __init__(s, data): s.data = data; s.message = type("M", (), {"text": "blocked msg"})(); s.edits = []; s.ans = []
        async def answer(s, *a, **k): s.ans.append(a)
        async def edit_message_text(s, t, **k): s.edits.append(t)
    class BU:
        def __init__(s, cq): s.callback_query = cq
    cq = CQ("mf:555555555555:1"); ran.clear()
    release.clear()
    await tg_bot.on_button(BU(cq), None); await asyncio.sleep(0.05)
    check("Force button starts the post with force and marks the message", ran == [("555555555555", True)] and "FORCED" in cq.edits[-1], (ran, cq.edits))
    cq2 = CQ("mf:555555555555:1"); await tg_bot.on_button(BU(cq2), None); await asyncio.sleep(0.05)
    check("a second Force tap while it runs does nothing", len(ran) == 1 and not cq2.edits)
    cq3 = CQ("mf:666666666666:0"); ran.clear(); await tg_bot.on_button(BU(cq3), None); await asyncio.sleep(0.05)
    check("Cancel button launches nothing", not ran and "CANCELLED" in cq3.edits[-1])
    release.set(); await asyncio.sleep(0.1)
    # photo + link in one message -> your picture
    class FObj:
        async def download_to_drive(s, path): _I.new("RGB", (200, 200), (10, 120, 200)).save(path, "JPEG")
    class PS:
        async def get_file(s): return FObj()
    class PMsg:
        def __init__(s, cap): s.caption = cap; s.photo = [PS()]; s.document = None
        async def reply_text(s, t, **k): replies.append(t)
    class PUpd:
        def __init__(s, cap): s.message = PMsg(cap); s.effective_chat = type("C", (), {"id": 1})()
    ran.clear(); imgs.clear(); release.clear()
    await tg_bot.on_photo(PUpd("https://x.com/a/status/123456789055"), None); await asyncio.sleep(0.05)
    check("photo with a link in the caption starts the lane with your picture", ran == [("123456789055", False)] and imgs and imgs[-1] and os.path.exists(imgs[-1]), (ran, imgs))
    await tg_bot.on_photo(PUpd("no link here"), None)
    check("photo without a link asks for the link in the caption", "caption" in replies[-1])
    release.set(); await asyncio.sleep(0.1)
    n = len(replies); await tg_bot.on_text(Upd("just chatting"), None)
    check("telegram: other text is ignored", len(replies) == n)

asyncio.run(go())

# ---- one real read of the public embed endpoint (read-only) ----
async def live_read():
    c = sqlite3.connect("file:" + os.path.join(HERE, "meme.db") + "?mode=ro", uri=True)
    i = c.execute("select ext_id from candidates where source='uxento' and raw like '%pbs.twimg.com%' order by id desc limit 1").fetchone()[0]
    manual.fetch_post = __import__("importlib").reload(manual).fetch_post
    r = await manual.fetch_post(i)
    check("REAL read: a post from our own feed parses (handle, text/media, id, url)", r and r["handle"] and r["id"] == i and r["url"].endswith(i) and r["source"] == "manual", r)
asyncio.run(live_read())
print("\nALL PASS" if ok else "\nSOME FAILED")
