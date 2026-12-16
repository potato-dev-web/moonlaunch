"""Telegram control (python-telegram-bot, long polling, no public URL).
Only TELEGRAM_CHAT_ID may control the bot: every other chat is ignored silently.
Plain text only (no parse_mode): tweet text is untrusted and must not be interpreted as markup."""
import asyncio
import logging
import os
import re
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import config
import db
import ingest_chain

log = logging.getLogger("tg")
CHAT_ID = int(config.TELEGRAM_CHAT_ID) if config.TELEGRAM_CHAT_ID.lstrip("-").isdigit() else None
MODES = ("shadow", "approve", "auto")

_app: Application | None = None
_pending: dict[int, asyncio.Future] = {}    # candidate id -> Future[str]


def enabled() -> bool:
    return _app is not None


def _ok(update: Update) -> bool:
    c = update.effective_chat
    return bool(c and CHAT_ID is not None and c.id == CHAT_ID)


async def alert(text: str):
    if _app is None or CHAT_ID is None:
        log.warning("ALERT (telegram off): %s", text)
        return
    try:
        await _app.bot.send_message(CHAT_ID, text[:3500])
    except Exception as e:
        log.warning("alert failed: %s", type(e).__name__)


async def offer_force(text: str, tweet_id: str):
    """A pasted post was blocked by the 'did anyone launch it first' check: tell you who, with Force / Cancel buttons."""
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Force (launch anyway)", callback_data=f"mf:{tweet_id}:1"),
                                InlineKeyboardButton("Cancel", callback_data=f"mf:{tweet_id}:0")]])
    if _app is None or CHAT_ID is None:
        log.warning("ALERT (telegram off): %s", text)
        return
    try:
        await _app.bot.send_message(CHAT_ID, text[:3500], reply_markup=kb, disable_web_page_preview=True)
    except Exception as e:
        log.warning("force offer failed: %s", type(e).__name__)


def reject_all_pending():
    for fut in list(_pending.values()):
        if not fut.done():
            fut.set_result("rejected")


async def ask(cid: int, caption: str, photo_path: str | None = None, timeout: int = 60, alt_photo: str | None = None) -> str:
    """Send an approval card; returns 'approved' | 'approved_alt' | 'rejected' | 'timeout' (timeout counts as reject).
    With alt_photo (a pasted post whose own picture was not used) the card has a second approve button that launches
    with that picture instead, and the picture is shown in a message just before the card."""
    if _app is None or CHAT_ID is None:
        return "rejected"
    if alt_photo:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Approve (card picture)", callback_data=f"ap:{cid}:1"),
                                    InlineKeyboardButton("Approve with POST picture", callback_data=f"ap:{cid}:2")],
                                   [InlineKeyboardButton("Reject", callback_data=f"ap:{cid}:0")]])
    else:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Approve", callback_data=f"ap:{cid}:1"),
                                    InlineKeyboardButton("Reject", callback_data=f"ap:{cid}:0")]])
    fut = asyncio.get_running_loop().create_future()
    _pending[cid] = fut
    msg = None
    try:
        if alt_photo:
            try:
                with open(alt_photo, "rb") as f:
                    await _app.bot.send_photo(CHAT_ID, f, caption="Option: the post's own picture (use the 'POST picture' button below)")
            except Exception as e:
                log.warning("alt picture preview failed: %s", type(e).__name__)
        if photo_path:
            with open(photo_path, "rb") as f:
                msg = await _app.bot.send_photo(CHAT_ID, f, caption=caption[:1000], reply_markup=kb)
        else:
            msg = await _app.bot.send_message(CHAT_ID, caption, reply_markup=kb)
        try:
            outcome = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            outcome = "timeout"
    except Exception as e:
        log.warning("approval card failed: %s", type(e).__name__)
        outcome = "rejected"
    finally:
        _pending.pop(cid, None)
    if msg:
        try:
            note = {"approved": "APPROVED", "approved_alt": "APPROVED (post picture)", "rejected": "REJECTED", "timeout": "TIMED OUT (rejected)"}[outcome]
            if photo_path:
                await msg.edit_caption(caption[:950] + f"\n\n-> {note}")
            else:
                await msg.edit_text(caption + f"\n\n-> {note}")
        except Exception:
            pass
    return outcome


# ---------------- handlers ----------------
def coin_links(mint: str, sig: str | None = None) -> str:
    t = f"pump.fun: https://pump.fun/coin/{mint}\nChart: https://dexscreener.com/solana/{mint}\nMint: {mint}"
    return t + (f"\nTx: https://solscan.io/tx/{sig}" if sig else "")


def sell_kb(mint: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Sell 50%", callback_data=f"sl:{mint}:50"),
                                  InlineKeyboardButton("Sell 100%", callback_data=f"sl:{mint}:100")]])


async def launched(sc: dict, mint: str, sig: str | None, dry: bool, dev: float | None = None):
    """The launch message: what it is, links to watch it as the dev, and sell buttons."""
    if _app is None or CHAT_ID is None:
        return
    head = ("DRY RUN launch (simulated: this coin does NOT exist on chain, links won't load)\n" if dry
            else "LAUNCHED\n")
    nodev = (config.DEV_BUY_SOL if dev is None else dev) <= 0
    text = (head + f"{sc.get('name')} (${sc.get('ticker')}) | score {sc.get('score')}\n"
            f"{str(sc.get('narrative') or '')[:200]}\n" + coin_links(mint, sig)
            + ("\nNo dev buy: nothing to sell; creator fees are claimed automatically." if nodev else
               f"\nExit rules sell automatically (50% at {config.EXIT_FIRST_X}x, rest at {config.EXIT_SECOND_X}x or when "
               f"volume dies); the buttons sell now."))
    try:
        await _app.bot.send_message(CHAT_ID, text[:3500], reply_markup=None if nodev else sell_kb(mint),
                                    disable_web_page_preview=True)
    except Exception as e:
        log.warning("launch message failed: %s", str(e)[:160])


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _ok(update):
        return  # unauthorized chat: ignore silently
    parts = (q.data or "").split(":")
    if parts[0] == "ap" and len(parts) == 3:
        fut = _pending.get(int(parts[1]) if parts[1].lstrip('-').isdigit() else None)
        if fut and not fut.done():
            res = {"1": "approved", "2": "approved_alt"}.get(parts[2], "rejected")
            fut.set_result(res)
            await q.answer("Rejected" if res == "rejected" else "Approved")
        else:
            await q.answer("Expired")
    elif parts[0] == "sl" and len(parts) == 3:          # first tap: ask to confirm (no accidental sells)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"Yes, sell {parts[2]}%", callback_data=f"sc:{parts[1]}:{parts[2]}"),
                                    InlineKeyboardButton("Cancel", callback_data="sx")]])
        await q.answer()
        await q.message.reply_text(f"Sell {parts[2]}% of the dev position in {parts[1][:6]}..?", reply_markup=kb)
    elif parts[0] == "sc" and len(parts) == 3 and parts[2] in ("50", "100"):
        await q.answer("Selling...")
        await q.edit_message_text(f"Selling {parts[2]}%...")
        import exit as exits                             # local import: avoids an import cycle
        res = await exits.manual_sell(parts[1], int(parts[2]))
        await q.edit_message_text(res)
    elif parts[0] == "live" and len(parts) == 2 and parts[1] == "confirm":
        config.DRY_RUN = False
        await _set_mode("approve")
        db.set_setting("live_run", "1")
        log.warning("LIVE via Telegram: DRY_RUN=False MODE=approve")
        await q.answer("LIVE")
        await q.edit_message_text("LIVE in APPROVE mode: real SOL is spent on launches you approve. /stop to stop, /status to check.")
    elif parts[0] == "mf" and len(parts) == 3 and parts[1].isdigit():
        if parts[2] == "1" and manual_handler is not None and parts[1] not in _manual_seen:
            await q.answer("Forcing")
            await q.edit_message_text(q.message.text + "\n\n-> FORCED: scoring again, a card follows in about a minute.")
            _start_manual(parts[1], True)
        elif parts[2] == "1":
            await q.answer("Already running")
        else:
            await q.answer("Cancelled")
            await q.edit_message_text(q.message.text + "\n\n-> CANCELLED: nothing launched.")
    elif parts[0] == "sx":
        await q.answer("Cancelled")
        await q.edit_message_text("Cancelled: nothing sold.")
    elif parts[0] == "mode" and len(parts) == 3 and parts[1] == "auto" and parts[2] == "confirm":
        await _set_mode("auto")
        await q.answer("Mode set to auto")
        await q.edit_message_text("Mode is now AUTO. Launches happen without approval (within caps).")
    else:
        await q.answer()


async def _set_mode(mode: str):
    config.MODE = mode
    if mode != "shadow":
        db.set_setting("killed", "0")
    log.warning("MODE set to %s via Telegram", mode)


async def cmd_mode(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _ok(update):
        return
    arg = (ctx.args[0].lower() if ctx.args else "")
    if arg not in MODES:
        await update.message.reply_text(f"Usage: /mode <{'|'.join(MODES)}>\nCurrent: {config.MODE}")
        return
    if arg == "auto":
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Yes, switch to AUTO", callback_data="mode:auto:confirm")]])
        await update.message.reply_text(
            f"AUTO launches without asking you (DRY_RUN={config.DRY_RUN}, dev buy {config.DEV_BUY_SOL} SOL, "
            f"max {config.MAX_LAUNCHES_PER_DAY}/day, budget {config.DAILY_SOL_BUDGET} SOL). Confirm?", reply_markup=kb)
        return
    await _set_mode(arg)
    await update.message.reply_text(f"Mode is now {arg.upper()}.")


async def cmd_devalt(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/devalt on | off | status : alternate the dev buy between 0 and the small buy, every other launch. Takes effect at the next launch."""
    if not _ok(update):
        return
    arg = (ctx.args[0].lower() if ctx.args else "status")
    if arg in ("on", "off"):
        db.set_setting("devbuy_alt", "1" if arg == "on" else "0")
    elif arg != "status":
        await update.message.reply_text("Usage: /devalt on | off | status")
        return
    c = db.conn()
    rows = c.execute("SELECT dev_buy_sol > 0 AS buy, COUNT(*) AS n FROM launches GROUP BY buy").fetchall()
    cnt = {int(r["buy"]): r["n"] for r in rows}
    await update.message.reply_text(
        f"Dev-buy alternation is {'ON' if config.alternate_on() else 'OFF'}. Arms: {config.DEV_BUY_ALT_ARM_SOL} SOL / 0 SOL. "
        f"Next launch: {config.next_dev_buy()} SOL. Launches so far: with dev buy {cnt.get(1, 0)}, without {cnt.get(0, 0)} "
        f"(includes dry runs).")


manual_handler = None          # set by main.py: async fn(tweet_id) -> reads, scores, sends the card
_manual_seen: dict[str, float] = {}
_manual_tasks: set = set()


_manual_img: dict[str, str] = {}      # tweet id -> the custom coin picture you sent with the link


def _start_manual(tid: str, force: bool, image: str | None = None):
    if image:
        _manual_img[tid] = image
    _manual_seen[tid] = time.time()
    _manual_last.update(tid=tid, t=time.time())
    t = asyncio.create_task(manual_handler(tid, force, _manual_img.get(tid)))
    _manual_tasks.add(t)
    t.add_done_callback(lambda f, k=tid: (_manual_tasks.discard(f), _manual_seen.pop(k, None)))


_manual_last = {"tid": None, "t": 0.0}      # the last pasted post: a bare "force" message re-runs it


async def on_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """A picture sent WITH an X link in its caption: make the coin from that post, with YOUR picture as the coin image."""
    if not _ok(update) or not update.message:
        return
    import manual
    m = update.message
    cap = m.caption or ""
    tid = manual.find_post_id(cap)
    if not tid:
        await m.reply_text("Put the X link in the caption of the picture (same message) and I will use the picture as the coin image.")
        return
    if manual_handler is None:
        await m.reply_text("The pipeline is not ready yet, try again in a minute.")
        return
    force = bool(re.search(r"\bforce\b", cap, re.I))
    if tid in _manual_seen and not force:
        await m.reply_text("Already working on that post. (Add the word 'force' to run it again.)")
        return
    try:
        f = await (m.photo[-1] if m.photo else m.document).get_file()
        import art
        os.makedirs(art.OUT_DIR, exist_ok=True)
        path = os.path.join(art.OUT_DIR, f"custom_{tid}_{int(time.time())}.jpg")
        await f.download_to_drive(path)
    except Exception as e:
        await m.reply_text(f"Could not download that picture ({type(e).__name__}). Try sending it again.")
        return
    await m.reply_text("Got it: your picture will be the coin image. Reading the post and scoring it; a card follows in about a minute. "
                       f"{'(Race check overridden: force.) ' if force else ''}"
                       f"{'(Not live: use /live first or no card is sent.)' if config.MODE == 'shadow' else ''}")
    _start_manual(tid, force, path)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """A message with an X post link = 'make a coin from this post'. A bare 'force' re-runs the last post with the
    'did anyone launch it first' check overridden. Anything else is ignored."""
    if not _ok(update) or not update.message or not update.message.text:
        return
    import manual
    text = update.message.text
    force = bool(re.search(r"\bforce\b", text, re.I))
    tid = manual.find_post_id(text)
    if not tid and force and text.strip().lower() in ("force", "/force") and _manual_last["tid"] \
            and time.time() - _manual_last["t"] < 900:
        tid = _manual_last["tid"]                       # "force" on its own refers to the last post you pasted
    if not tid:
        return
    if manual_handler is None:
        await update.message.reply_text("The pipeline is not ready yet, try again in a minute.")
        return
    if tid in _manual_seen and not force:               # still being worked on (cleared when the run ends)
        await update.message.reply_text("Already working on that post. (Add the word 'force' to run it again.)")
        return
    await update.message.reply_text("Got it. Reading the post and scoring it; a card follows in about a minute. "
                                    f"{'(Race check overridden: force.) ' if force else ''}"
                                    f"{'(Not live: use /live first or no card is sent.)' if config.MODE == 'shadow' else ''}")
    _start_manual(tid, force)


async def cmd_live(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/live : start REAL launching in approve mode (every launch still needs your Approve tap). Asks to confirm first."""
    if not _ok(update):
        return
    if not config.DRY_RUN and config.MODE != "shadow":
        await update.message.reply_text(f"Already live in {config.MODE.upper()} mode. /stop to stop.")
        return
    import sol
    try:
        bal = await sol.balance_sol(force=True)
    except Exception as e:
        await update.message.reply_text(f"Cannot read the wallet balance ({type(e).__name__}): not going live.")
        return
    per = config.create_cost(config.DEV_BUY_ALT_ARM_SOL if config.alternate_on() else config.DEV_BUY_SOL) + (config.DEV_BUY_ALT_ARM_SOL if config.alternate_on() else config.DEV_BUY_SOL)
    if bal < 2 * per or not config.PINATA_JWT:
        await update.message.reply_text(f"Not going live: wallet {bal:.4f} SOL (needs >= {2 * per:.4f}) or PINATA_JWT missing.")
        return
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Yes, GO LIVE (real SOL)", callback_data="live:confirm"),
                                InlineKeyboardButton("Cancel", callback_data="sx")]])
    await update.message.reply_text(
        f"GO LIVE spends REAL SOL on launches you approve.\nWallet {bal:.4f} SOL | min score {config.min_score()} | "
        f"dev buy {'alternating 0 / ' + str(config.DEV_BUY_ALT_ARM_SOL) if config.alternate_on() else config.DEV_BUY_SOL} SOL | "
        f"max {config.MAX_LAUNCHES_PER_DAY}/day | daily budget {config.DAILY_SOL_BUDGET} SOL | loss stop {config.LOSS_STOP_SOL} SOL.\n"
        f"Every launch still shows a card and waits for your Approve. /stop turns it all off. Confirm?", reply_markup=kb)


async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/stop : shadow mode + DRY_RUN back on + pending cards rejected. Open positions and fee claims keep being handled."""
    if not _ok(update):
        return
    _go_dry()
    await update.message.reply_text("STOPPED: shadow mode, DRY_RUN on, pending approvals rejected. No new launches. "
                                    "Open coins are still watched and their fees claimed. /live to start again.")


def _go_dry():
    config.MODE = "shadow"
    config.DRY_RUN = True
    db.set_setting("live_run", "0")
    db.set_setting("killed", "1")
    reject_all_pending()
    log.warning("STOP via Telegram: shadow + DRY_RUN")


async def cmd_kill(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _ok(update):
        return
    config.MODE = "shadow"
    db.set_setting("killed", "1")
    reject_all_pending()
    await update.message.reply_text("KILLED: mode is SHADOW, pending approvals rejected. /mode approve to resume.")


def _llm_health_line(c) -> str:
    """Last 24 h: share of LLM calls that worked, posts lost to LLM errors, posts parked for retry."""
    since = time.time() - 86400
    ok, n = c.execute("SELECT COALESCE(SUM(ok),0), COUNT(*) FROM llm_log WHERE ts>=?", (since,)).fetchone()
    lost = c.execute("SELECT COUNT(*) FROM candidates WHERE ts>=? AND decision IN ('error:api','skip:llm-budget')",
                     (since,)).fetchone()[0]
    wait = c.execute("SELECT COUNT(*) FROM candidates WHERE decision IN ('retry:llm','retry:inflight')").fetchone()[0]
    bad = lost > 0 or wait > 0 or (n >= 20 and ok / n < 0.9)
    return (f"{'WARNING: ' if bad else ''}LLM health 24h: {ok}/{n} calls ok | posts lost to LLM errors/budget {lost} | "
            f"waiting for retry {wait}")


def status_text() -> str:
    import gate  # local import: gate imports this module
    c = db.conn()
    t0 = gate._today_start()
    dec = c.execute("SELECT COALESCE(decision,'pending') d, COUNT(*) n FROM candidates WHERE ts>=? GROUP BY d "
                    "ORDER BY n DESC LIMIT 8", (t0,)).fetchall()
    best = c.execute("SELECT json_extract(score,'$.score') s, json_extract(score,'$.ticker') t, decision FROM candidates "
                     "WHERE ts>=? AND score IS NOT NULL ORDER BY s DESC LIMIT 3", (t0,)).fetchall()
    last_msg = ingest_chain.bw["last_msg"]
    lines = [
        f"MODE {config.MODE.upper()} | DRY_RUN {config.DRY_RUN} | killed={db.get_setting('killed', '0')}",
        f"Launches today {gate.launches_today()}/{config.MAX_LAUNCHES_PER_DAY} | spend {gate.spend_today():.4f}/"
        f"{config.DAILY_SOL_BUDGET} SOL | net {gate.net_pnl_today():+.4f} SOL",
        "Loss stop: {n} matured live launches, est. {net:+.4f} SOL ({paid_back} paid back); trips below -{lim} SOL "
        "after {m}".format(**gate.loss_stop_status(), lim=config.LOSS_STOP_SOL, m=config.LOSS_STOP_MIN_LAUNCHES),
        f"Min score {config.MIN_SCORE} | dev buy {config.DEV_BUY_SOL} SOL" + (f" | ALTERNATING 0 / {config.DEV_BUY_ALT_ARM_SOL} (next: {config.next_dev_buy()}, done {db.get_setting('devbuy_alt_n', '0')})" if config.alternate_on() else ""),
        "Candidates today: " + (", ".join(f"{r['d']} {r['n']}" for r in dec) or "none"),
        "Best scores: " + (", ".join(f"{r['s']} ${r['t']}" for r in best) or "none"),
        f"Chain: {len(ingest_chain.stats)} coins tracked, stream "
        f"{'live' if time.time() - last_msg < 30 else 'SILENT'}, {db.usage_get('stream_mb')} MB today",
        f"LLM calls today {db.usage_get('llm_calls')}",
        _llm_health_line(c),
    ]
    return "\n".join(lines)


BANDS = ((0, 30), (30, 50), (50, 75), (75, 101))


def stats_text() -> str:
    """Does the score predict anything? For each score band: of the coins others launched on the same narrative
    (shadow_eval, measured 1h after the post), how many reached break-even volume, vs. the base rate of ALL coins.
    Volume includes the creator's own trades (coin_stats can't separate them), for both sides alike."""
    import json
    c = db.conn()
    be = config.BREAKEVEN_VOL_SOL
    rows = c.execute("SELECT json_extract(c.score,'$.score') s, e.others FROM shadow_eval e "
                     "JOIN candidates c ON c.id = e.candidate_id").fetchall()
    lines = [f"Hit = a copy with >= {be} SOL volume (pays a launch back at 0.30% creator fee)"]
    for lo, hi in BANDS:
        nar = copies = hits = nar_hit = 0
        for r in rows:
            if r["s"] is None or not lo <= r["s"] < hi:
                continue
            others = [o for o in json.loads(r["others"] or "[]") if o.get("vol_sol") is not None]
            nar += 1
            copies += len(others)
            h = sum(1 for o in others if o["vol_sol"] >= be)
            hits += h
            nar_hit += h > 0
        if nar:
            lines.append(f"score {lo}-{hi - 1}: {nar} posts, {copies} copies, copy hit rate "
                         f"{(hits / copies if copies else 0):.0%}, posts with any hit {nar_hit / nar:.0%}")
        else:
            lines.append(f"score {lo}-{hi - 1}: no data yet")
    now = time.time()
    base = c.execute("SELECT COUNT(*) n, SUM(s.vol_sol >= ?) h FROM coins k JOIN coin_stats s USING(mint) "
                     "WHERE k.ts BETWEEN ? AND ?", (be, now - 86400, now - 3600)).fetchone()
    if base["n"]:
        lines.append(f"Base rate, all coins (last 24h, >1h old): {base['h'] / base['n']:.0%} of {base['n']}")
    lines.append(f"Posts waiting for their 1h check: "
                 f"{c.execute('SELECT COUNT(*) FROM candidates WHERE score IS NOT NULL AND ts > ?', (now - 3600,)).fetchone()[0]}")
    e = edge_numbers(config.MIN_SCORE)
    lines.append(f"Auto-mode check (score >= {config.MIN_SCORE}): {e['posts']}/{EDGE_MIN_POSTS} posts, "
                 f"{'PROVEN' if e['proven'] else 'not proven yet'} (needs {EDGE_MIN_LIFT}x the base rate)")
    return "\n".join(lines)


EDGE_MIN_POSTS = 50      # posts at/above MIN_SCORE with a 1h check, before we believe anything
EDGE_MIN_LIFT = 1.5      # their copies must get real volume 1.5x as often as the average coin
REAL_VOL_SOL, REAL_BUYERS = 5, 20   # "real volume" (replay: ~10% of all coins)


def _real(vol, buyers) -> bool:
    return (vol or 0) >= REAL_VOL_SOL and (buyers or 0) >= REAL_BUYERS


def edge_numbers(min_score: int) -> dict:
    """Copies of posts scoring >= min_score vs all coins: how often they got REAL volume (>= 5 SOL from >= 20 buyers).
    Raw break-even volume is useless here: ~60% of all coins reach it through creator/bot trades alone."""
    import json
    c = db.conn()
    posts = copies = hits = 0
    for r in c.execute("SELECT e.others FROM shadow_eval e JOIN candidates c ON c.id = e.candidate_id "
                       "WHERE json_extract(c.score,'$.score') >= ?", (min_score,)):
        others = [o for o in json.loads(r["others"] or "[]") if o.get("vol_sol") is not None]
        posts += 1
        copies += len(others)
        hits += sum(1 for o in others if _real(o.get("vol_sol"), o.get("buyers")))
    now = time.time()
    b = c.execute("SELECT COUNT(*) n, SUM(s.vol_sol >= ? AND s.buyers >= ?) h FROM coins k JOIN coin_stats s USING(mint) "
                  "WHERE k.ts BETWEEN ? AND ?", (REAL_VOL_SOL, REAL_BUYERS, now - 86400, now - 3600)).fetchone()
    base = (b["h"] or 0) / b["n"] if b["n"] else None
    rate = hits / copies if copies else None
    proven = (posts >= EDGE_MIN_POSTS and copies >= EDGE_MIN_POSTS and base and rate is not None
              and rate >= EDGE_MIN_LIFT * base)
    return {"posts": posts, "copies": copies, "rate": rate, "base": base, "proven": bool(proven)}


async def offer_auto_if_proven():
    """Called every 30 min. Once the evidence is there, ask once (per MIN_SCORE) with a button. Never switches itself."""
    if _app is None or config.MODE != "approve":
        return
    e = edge_numbers(config.MIN_SCORE)
    key = f"edge_offered_{config.MIN_SCORE}"
    if not e["proven"] or db.get_setting(key) == "1":
        return
    db.set_setting(key, "1")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Switch to AUTO", callback_data="mode:auto:confirm")]])
    await _app.bot.send_message(
        CHAT_ID,
        f"The picks look better than chance.\nPosts scoring >= {config.MIN_SCORE}: {e['posts']}. Their copies reached "
        f"real volume (>= {REAL_VOL_SOL} SOL from >= {REAL_BUYERS} buyers) {e['rate']:.0%} of the time vs {e['base']:.0%} for all coins.\n"
        f"AUTO launches without asking you (DRY_RUN={config.DRY_RUN}, max {config.MAX_LAUNCHES_PER_DAY}/day, "
        f"dev buy {config.DEV_BUY_SOL} SOL). Tap to switch, or ignore.", reply_markup=kb)


async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _ok(update):
        await update.message.reply_text(stats_text())


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _ok(update):
        await update.message.reply_text(status_text())


async def _testcard_flow():
    """Rehearsal: a real approval card for the best-scored post of the last 24 h; Approve runs launch.run, which under
    DRY_RUN only builds, signs and SIMULATES. Refuses outright when DRY_RUN is off. The candidate row is not changed."""
    import art, gate, launch, json as _j, time as _t   # local imports: those modules import this one
    if not config.DRY_RUN:
        await alert("/testcard refused: DRY_RUN is off, a test card could launch for real.")
        return
    queued = _j.loads(db.get_setting("testcards", "[]"))   # re-scored examples queued for rehearsal, newest first
    if queued:
        item = queued.pop(0)
        db.set_setting("testcards", _j.dumps(queued))
        r = {"id": item["cid"]}
        p, sc = item["p"], item["sc"]
    else:
        r = db.conn().execute("SELECT id, raw, score FROM candidates WHERE score LIKE '{%' AND ts>=? "
                              "ORDER BY json_extract(score,'$.score') DESC LIMIT 1", (_t.time() - 86400,)).fetchone()
        if not r:
            await alert("/testcard: no scored post in the last 24 h to test with.")
            return
        p, sc = _j.loads(r["raw"]), _j.loads(r["score"])
    if not sc.get("name") or not sc.get("ticker"):
        await alert("/testcard: best post has no name/ticker (Haiku-only score); try again later.")
        return
    rc = {"ok": True, "count": 0, "examples": []}
    photo = art.coin_image(sc)
    caption = "TEST CARD (rehearsal, DRY_RUN: nothing is sent)\n" + gate.card_text(p, sc, rc, r["id"])
    outcome = await ask(r["id"], caption, photo, timeout=60)
    if outcome != "approved":
        await alert(f"Test card result: {outcome}. Nothing launched (as expected for a reject/timeout).")
        return
    res = await launch.run(p, sc, rc, r["id"], photo)
    await alert(f"Test card approved -> {res} | {sc.get('name')} (${sc.get('ticker')}) | DRY_RUN={config.DRY_RUN}. "
                f"The launch was built, signed and simulated; nothing was sent.")


async def cmd_positions(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _ok(update):
        return
    import time as _tm
    import ingest_chain
    rows = db.conn().execute("SELECT p.*, l.name, l.ticker FROM positions p LEFT JOIN launches l USING(mint) "
                             "WHERE p.sold_all=0 ORDER BY p.created_ts DESC LIMIT 10").fetchall()
    if not rows:
        await update.message.reply_text("No open positions.")
        return
    for r in rows:
        st = ingest_chain.stats.get(r["mint"])
        ratio = f"{st['last'] / r['entry_mcap_sol']:.2f}x entry" if st and r["entry_mcap_sol"] else "no price yet"
        age = (_tm.time() - r["created_ts"]) / 60
        await update.message.reply_text(
            f"{r['name']} (${r['ticker']}) | {'DRY' if r['dry_run'] else 'REAL'} | {age:.0f} min | {ratio}"
            f"{' | 50% sold' if r['sold50'] else ''}\n" + coin_links(r["mint"]),
            reply_markup=sell_kb(r["mint"]), disable_web_page_preview=True)


PNL_START_SOL = 0.21348      # wallet balance just before the first real launch (set in settings 'pnl_start_sol' to change)


async def pnl_text() -> str:
    """Up or down? Wallet balance vs where it started, plus what is not in the wallet yet: unsold dev-buy tokens at the
    current price and unclaimed creator fees. Prices come from the trade stream, so it is an ESTIMATE (a real sell gets a bit less)."""
    import ingest_chain
    import sol
    c = db.conn()
    start = float(db.get_setting("pnl_start_sol", PNL_START_SOL))
    try:
        bal = await sol.balance_sol(force=True)
    except Exception as e:
        return f"Cannot read the wallet balance ({type(e).__name__})."
    rows = c.execute("SELECT l.*, p.sold_all, p.left_frac, p.sold50, p.entry_mcap_sol, p.proceeds_est_sol "
                     "FROM launches l LEFT JOIN positions p USING(mint) WHERE l.dry_run=0 AND COALESCE(l.status,'ok')='ok' "
                     "ORDER BY l.ts DESC").fetchall()
    open_val, fee_est, lines = 0.0, 0.0, []
    try:
        import importlib
        exits = importlib.import_module("exit")
        exits._load_fee_state()
        fee_vol = dict(exits._fee_vol)
    except Exception:
        fee_vol = {}
    for r in rows:
        st = ingest_chain.stats.get(r["mint"])
        vol = (st["vol"] if st else fee_vol.get(r["mint"], 0.0)) or 0.0
        fees = vol * 0.003
        fee_est += fees
        dev = r["dev_buy_sol"] or 0.0
        if dev > 0 and r["sold_all"] is not None:
            ratio = (st["last"] / r["entry_mcap_sol"]) if st and r["entry_mcap_sol"] else None
            left = r["left_frac"] if r["left_frac"] is not None else (0.5 if r["sold50"] else 1.0)
            val = (dev * ratio * left if (ratio is not None and not r["sold_all"]) else 0.0)
            open_val += val
            dv = (f"dev buy {dev:g} -> {val + (r['proceeds_est_sol'] or 0):.4f} now ({ratio:.2f}x)" if ratio is not None
                  else f"dev buy {dev:g} (no price yet)") if not r["sold_all"] else f"dev buy {dev:g} sold (proceeds ~{(r['proceeds_est_sol'] or 0):.4f})"
        else:
            dv = "no dev buy"
        lines.append(f"- {r['name']} ${r['ticker']}: {dv}; volume {vol:.1f} SOL (fees ~{fees:.4f})")
    claimed = c.execute("SELECT COALESCE(SUM(fees_earned_sol),0) FROM outcomes WHERE mint IN (SELECT mint FROM launches WHERE dry_run=0)").fetchone()[0]
    unclaimed = max(fee_est - claimed, 0.0)
    wallet_delta = bal - start
    total = wallet_delta + open_val + unclaimed
    head = (f"WALLET {bal:.4f} SOL (started {start:.4f}): {wallet_delta:+.4f}\n"
            f"+ open dev-buy tokens at current price ~{open_val:.4f}\n"
            f"+ unclaimed creator fees ~{unclaimed:.4f} (claimed so far {claimed:.4f})\n"
            f"= ESTIMATED RESULT {total:+.4f} SOL\n"
            f"(estimate: the stream price, a real sell returns a bit less)\n")
    return head + (f"\n{len(rows)} real launch(es):\n" + "\n".join(lines[:12]) if lines else "\nNo real launches yet.")


async def cmd_pnl(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/pnl : am I up or down? (wallet + open positions + unclaimed fees)"""
    if _ok(update):
        await update.message.reply_text((await pnl_text())[:3900])


async def cmd_testcard(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _ok(update):
        await update.message.reply_text("Sending a test approval card (DRY_RUN)...")
        t = asyncio.create_task(_testcard_flow())     # a task: the card's button press must reach the bot meanwhile
        _bg.add(t)
        t.add_done_callback(_bg.discard)


_bg: set = set()


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _ok(update):
        await update.message.reply_text("/status  - state and today's numbers\n/stats  - does the score predict copies that pay back?\n/mode <shadow|approve|auto>\n"
                                        "/kill  - force shadow, reject pending cards\n/testcard  - rehearsal approval card (DRY_RUN only)\n/positions  - open coins: links + sell buttons\n(paste an X post link: builds a coin card from it)\n/pnl  - am I up or down? (wallet, open positions, fees)\n/live  - start real launching (approve mode, asks to confirm)\n/stop  - stop launching (shadow + dry run)\n/devalt <on|off|status>  - alternate dev buy 0 / small every other launch")


async def run():
    global _app
    if not config.TELEGRAM_BOT_TOKEN or CHAT_ID is None:
        log.warning("Telegram OFF: set TELEGRAM_BOT_TOKEN and a numeric TELEGRAM_CHAT_ID in .env "
                    "(approve mode needs it; shadow mode works without)")
        return
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).concurrent_updates(True).build()
    only_me = filters.Chat(chat_id=CHAT_ID)
    app.add_handler(CommandHandler("status", cmd_status, filters=only_me))
    app.add_handler(CommandHandler("testcard", cmd_testcard, filters=only_me))
    app.add_handler(CommandHandler("positions", cmd_positions, filters=only_me))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=only_me))
    app.add_handler(CommandHandler("mode", cmd_mode, filters=only_me))
    app.add_handler(CommandHandler("kill", cmd_kill, filters=only_me))
    app.add_handler(CommandHandler("live", cmd_live, filters=only_me))
    app.add_handler(CommandHandler(["pnl", "pno"], cmd_pnl, filters=only_me))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & only_me, on_text))
    app.add_handler(MessageHandler((filters.PHOTO | filters.Document.IMAGE) & only_me, on_photo))
    app.add_handler(CommandHandler("stop", cmd_stop, filters=only_me))
    app.add_handler(CommandHandler("devalt", cmd_devalt, filters=only_me))
    app.add_handler(CommandHandler(["help", "start"], cmd_help, filters=only_me))
    app.add_handler(CallbackQueryHandler(on_button))
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    _app = app
    log.info("Telegram bot running (long polling); only chat %s may control it", CHAT_ID)
    await alert(f"Meme Launcher online. Mode {config.MODE.upper()}, DRY_RUN={config.DRY_RUN}.")
    try:
        await asyncio.Event().wait()
    finally:
        await app.updater.stop(); await app.stop(); await app.shutdown()
