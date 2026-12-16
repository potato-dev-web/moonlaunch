"""Wires everything. Currently: ingest -> filter -> triage -> score -> log (MODE=shadow behaviour).
Race check, gate, Telegram and launch get plugged in at the marked spots in later steps."""
import asyncio
import json
import logging
import os
import time

import art
import config
import db
import exit as exits
import filter as flt
import gate
import ingest_chain
import launch
import manual
import race
import score as scorer
import server
import tg_bot
import theme
import trend
import engagement
import vamp

log = logging.getLogger("main")
MAX_LLM_CALLS_PER_DAY = int(os.getenv("MAX_LLM_CALLS_PER_DAY", "1500"))  # spend guard
api_failures = {"n": 0}


def llm_budget_ok(n: int = 1) -> bool:
    """Persistent per-day counter, so a restart can't reset the guard."""
    if db.usage_get("llm_calls") + n > MAX_LLM_CALLS_PER_DAY:
        return False
    db.usage_add("llm_calls", n)
    return True


def llm_refund(n: int = 1):
    """A call that failed with ApiError did no work: give its slot back, so an outage can't use up the day's budget
    (16 Dec: failed calls were counted, 721 posts then got skip:llm-budget)."""
    if n > 0:
        db.usage_add("llm_calls", -n)


TRIAGE_BATCH = 8          # posts per Haiku call: one call per post fell ~45 posts (~3.6 min) behind the feed
# The gate rejects posts older than APPROVE_MAX_POST_AGE_S; leave ~30 s for scoring, so older ones are not worth a call.
MAX_POST_AGE_S = max(60, config.APPROVE_MAX_POST_AGE_S - 30)
# Pacing: with ~330 posts/h reaching triage, one call per post used the whole 1500/day budget by early evening and left
# the pipeline blind until midnight. Spread calls over the rest of the day: wait (collecting posts) until
# seconds_left_today / calls_left has passed since the last call, or until a batch is full.
TRIAGE_PACING = os.getenv("TRIAGE_PACING", "true").lower() != "false"
TRIAGE_PRIORITY = os.getenv("TRIAGE_PRIORITY", "false").lower() == "true"   # proven/hot/quote posts skip triage
HAIKU_GATE = int(os.getenv("HAIKU_GATE", "25"))   # 0 = off (every triage-kept post goes straight to Sonnet)
triage_q: asyncio.Queue = asyncio.Queue()
_llm_down = {"alerted": False, "t": 0.0, "err": "", "bad": False, "ok_t": 0.0}   # alert state + last LLM health
_score_tasks: set = set()

# Retry queue: when an LLM call fails the post is parked (decision retry:llm, kept in the DB so a restart can't lose it)
# and re-fed by retry_loop once calls work again. Retried posts are too late to launch on (the gate checks the post's age)
# but still count for the back-test.
RETRY_DECISION = "retry:llm"
RETRY_MAX_AGE_S = 48 * 3600           # older than this: give up (error:api)
RETRY_MAX_TRIES = 20                  # failures while other LLM calls work = the post itself is the problem
RETRY_BATCH = 16                      # posts re-fed per minute when calls work (8 as a probe while they don't)
RETRY_BUDGET_FRAC = 0.5               # only drain the backlog while under this share of the day's LLM budget
_tries: dict = {}


def mark_retry(cid):
    """LLM call failed: park the post for retry instead of losing it."""
    if time.time() - _llm_down["ok_t"] < 300:        # other calls work, so this failure is about this post
        _tries[cid] = _tries.get(cid, 0) + 1
    db.update_candidate(cid, decision="error:api" if _tries.get(cid, 0) >= RETRY_MAX_TRIES else RETRY_DECISION)


async def note_llm_ok():
    """Any successful LLM call: clear the outage flag and, after an alerted outage, say it's over."""
    _llm_down["bad"] = False
    _llm_down["ok_t"] = time.time()
    if _llm_down["alerted"]:
        _llm_down["alerted"] = False
        await tg_bot.alert("LLM calls work again: scoring has resumed. Posts missed meanwhile are being re-scored.")


async def retry_once() -> int:
    """Re-feed parked posts (newest first), only when the live queue is idle and the day's budget has room."""
    if triage_q.qsize() > 0 or db.usage_get("llm_calls") >= MAX_LLM_CALLS_PER_DAY * RETRY_BUDGET_FRAC:
        return 0
    rows = db.conn().execute("SELECT id, raw, triage, ts FROM candidates WHERE decision=? ORDER BY id DESC LIMIT ?",
                             (RETRY_DECISION, 8 if _llm_down["bad"] else RETRY_BATCH)).fetchall()
    n = 0
    for r in rows:
        cid = r["id"]
        if time.time() - r["ts"] > RETRY_MAX_AGE_S:
            db.update_candidate(cid, decision="error:api")
            continue
        try:
            p = json.loads(r["raw"])
        except (TypeError, json.JSONDecodeError):
            db.update_candidate(cid, decision="error:bad-raw")
            continue
        p.update(_cid=cid, _retry=True, _t_capture=r["ts"])
        p["uxento_flag"] = bool(db.get_suggestion(p.get("id")))
        p["_fast"] = fast_lane(p)
        db.update_candidate(cid, decision="retry:inflight")
        tri = None
        try:
            tri = json.loads(r["triage"]) if r["triage"] else None
        except json.JSONDecodeError:
            pass
        if tri and tri.get("keep"):           # failed in the score stage: triage already passed
            t = asyncio.create_task(score_stage(p))
            _score_tasks.add(t)
            t.add_done_callback(_score_tasks.discard)
        else:
            await triage_q.put(p)
        n += 1
    return n


async def retry_loop():
    last_probe = 0.0
    while True:
        await asyncio.sleep(60)
        try:
            if _llm_down["bad"] and time.time() - last_probe < 120:
                continue                                  # while calls fail, probe with one small chunk every 2 min
            last_probe = time.time()
            n = await retry_once()
            if n:
                log.info("retry: re-fed %d posts parked by LLM errors", n)
        except Exception:
            log.exception("retry loop failed")
_pace = {"last": 0.0, "lock": None}


_proven = {"t": 0.0, "set": frozenset()}
PROVEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "proven_accounts.json")


def proven_accounts() -> frozenset:
    """Handles whose posts the market keeps copying (backtest/proven_accounts.py, refreshed daily). Reloaded every 10 min."""
    if time.time() - _proven["t"] > 600:
        _proven["t"] = time.time()
        try:
            _proven["set"] = frozenset(json.load(open(PROVEN_FILE, encoding="utf-8"))["accounts"])
        except Exception:
            pass   # missing/broken file: keep the last good set
    return _proven["set"]


def fast_lane(p: dict) -> bool:
    """Strong early signals skip the triage pacing wait: a word spreading across accounts, or a proven account.
    Speed matters: ~25% of copied posts get their first copy within 90 s."""
    return bool(p.get("hot")) or (p.get("handle") or "").lower() in proven_accounts()


def pace_spacing_s() -> float:
    """Seconds to keep between triage calls so the remaining budget lasts until midnight."""
    if not TRIAGE_PACING:
        return 0.0
    lt = time.localtime()
    secs_left = 86400 - (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)
    used = db.usage_get("llm_calls")
    calls_left = MAX_LLM_CALLS_PER_DAY - used
    if calls_left <= 0:
        return 0.0                                  # llm_budget_ok() rejects anyway
    # Each triage batch also triggers Haiku-gate and Sonnet calls for the posts it keeps: space batches by the
    # measured total calls per batch today (at least 1; 4 until there are 5 batches to measure).
    batches = db.usage_get("triage_batches")
    per_batch = max(1.0, used / batches) if batches >= 5 else 4.0
    return secs_left / calls_left * per_batch


async def process(p: dict):
    """Filter stage (no LLM). Passing posts go to the batched triage queue."""
    cid = p["_cid"]
    if p.get("source") != "vamp":
        p["hot"] = trend.observe(p)    # same new word from several accounts in the last 10 min
        theme.observe_feed(p.get("text"), p.get("handle") or p.get("author"))   # feed-side corroboration (theme.py v2)
    keep, why = flt.check(p)
    if not keep:
        db.update_candidate(cid, filter_pass=0, decision=f"drop:{why}")
        return
    db.update_candidate(cid, filter_pass=1)
    theme.record(cid, p.get("text"))      # log-only: did earlier coins on this post's words run? (see theme.py)
    # The gate rejects non-vamp posts from accounts under APPROVE_MIN_FOLLOWERS: don't spend LLM calls on them.
    if p.get("source") != "vamp" and int(p.get("followers") or 0) < config.APPROVE_MIN_FOLLOWERS:
        db.update_candidate(cid, decision="skip:small-account(pre-llm)")
        return
    # Speed: no fixed wait. The Uxento flag is looked up now and again after triage, before scoring.
    p["uxento_flag"] = bool(db.get_suggestion(p.get("id")))
    p["_t_capture"] = (db.conn().execute("SELECT ts FROM candidates WHERE id=?", (cid,)).fetchone() or [time.time()])[0]
    p["_fast"] = fast_lane(p)
    await triage_q.put(p)


async def triage_loop():
    """Take whatever is waiting (up to TRIAGE_BATCH), drop stale posts, triage the rest in ONE Haiku call."""
    fails = 0
    if _pace["lock"] is None:
        _pace["lock"] = asyncio.Lock()
    while True:
        async with _pace["lock"]:   # one loop collects at a time; calls may still overlap
            batch = [await triage_q.get()]
            deadline = _pace["last"] + pace_spacing_s()
            while len(batch) < TRIAGE_BATCH:
                if any(x.get("_fast") for x in batch):
                    break                      # fast lane: send now, don't wait out the pacing gap
                if not triage_q.empty():
                    batch.append(triage_q.get_nowait())
                    continue
                wait = deadline - time.time()
                if wait <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(triage_q.get(), timeout=wait))
                except asyncio.TimeoutError:
                    break
            _pace["last"] = time.time()
        fresh = []
        for p in batch:
            if time.time() - p["_t_capture"] > MAX_POST_AGE_S and not p.get("_retry"):
                db.update_candidate(p["_cid"], decision="skip:stale")
            else:
                fresh.append(p)
        if TRIAGE_PRIORITY and fresh:
            # Back-test (3,141 posts): posts from proven accounts are copied 40% vs 12%, quotes 23% vs 14%; strict triage
            # (and the loose variant) show no lift. So these skip triage and go straight to the score gate; the rest
            # get the strict triage call.
            prio = [p for p in fresh if p.get("_fast") or p.get("kind") == "quote"]
            fresh = [p for p in fresh if p not in prio]
            for p in prio:
                db.update_candidate(p["_cid"], triage={"keep": True, "reason": "priority: proven/hot/quote"})
                t = asyncio.create_task(score_stage(p))
                _score_tasks.add(t)
                t.add_done_callback(_score_tasks.discard)
        if not fresh:
            continue
        if not llm_budget_ok(1):
            for p in fresh:
                db.update_candidate(p["_cid"], decision="skip:llm-budget")
            continue
        try:
            db.usage_add("triage_batches")
            res = await scorer.triage_batch(fresh)
            fails = 0
            await note_llm_ok()
        except scorer.ApiError as e:
            _llm_down["err"] = str(e)
            _llm_down["bad"] = True
            llm_refund(1)                       # the failed call did no work: don't count it against the day's budget
            db.usage_add("triage_batches", -1)
            for p in fresh:
                mark_retry(p["_cid"])           # parked for retry_loop, not lost
            fails += 1
            if fails >= 3:
                log.error("LLM failing repeatedly (check Claude plan limits). Pausing 120s.")
                if not _llm_down["alerted"] or time.time() - _llm_down["t"] > 6 * 3600:   # once per outage, again after 6 h
                    _llm_down.update(alerted=True, t=time.time())
                    await tg_bot.alert("LLM calls keep failing, so no posts are being scored. Last error: "
                                       f"{str(e_last)[:120] if (e_last := _llm_down.get('err')) else 'see main.log'}. "
                                       "Check your Claude usage/credit. Posts are still captured; I'll message when it recovers.")
                await asyncio.sleep(120)
            continue
        except Exception:
            log.exception("triage batch failed")
            for p in fresh:
                db.update_candidate(p["_cid"], decision="error:exception")
            continue
        log.info("triaged %d posts in one call (%d stale skipped, %d waiting)", len(fresh), len(batch) - len(fresh),
                 triage_q.qsize())
        for p, tri in zip(fresh, res):
            cid = p["_cid"]
            if tri is None:
                db.update_candidate(cid, decision="error:triage-parse")
                continue
            db.update_candidate(cid, triage=tri)
            if not tri["keep"]:
                db.update_candidate(cid, decision="drop:triage")
                continue
            t = asyncio.create_task(score_stage(p))   # scoring runs alongside the next triage batch
            _score_tasks.add(t)
            t.add_done_callback(_score_tasks.discard)


async def score_stage(p: dict):
    cid = p["_cid"]
    try:
        await _score_stage(p)
    except scorer.ApiError as e:
        _llm_down["err"] = str(e)
        _llm_down["bad"] = True
        llm_refund(p.pop("_pending", 0))        # only the call that failed; earlier successful ones stay counted
        mark_retry(cid)
    except Exception:
        log.exception("score stage failed for #%s", cid)
        db.update_candidate(cid, decision="error:exception")


async def _score_stage(p: dict):
    cid = p["_cid"]
    if not llm_budget_ok(1):
        db.update_candidate(cid, decision="skip:llm-budget")
        return
    p["_pending"] = 1                            # slot reserved for the call about to run (refunded if it fails)
    p["uxento_flag"] = p["uxento_flag"] or bool(db.get_suggestion(p.get("id")))
    row = db.conn().execute("SELECT ts FROM candidates WHERE id=?", (cid,)).fetchone()
    img = await scorer.fetch_image(p)          # the models see the post's picture (memes are often the image)
    try:
        await _score_with(p, cid, row, img)
    finally:
        scorer.drop_image(img)


async def _score_with(p: dict, cid: int, row, img: str | None):
    gate_sc = None
    if HAIKU_GATE > 0:
        # Cheap Haiku score first; Sonnet (~23x the cost) only for posts Haiku rates >= HAIKU_GATE.
        # A/B on 173 posts (backtest/haiku_vs_sonnet.json): gate 25 sent 39% on and kept 9 of Sonnet's top 10.
        gate_sc = await scorer.score(p, model=scorer.HAIKU, image=img)
        p["_pending"] = 0
        await note_llm_ok()
        if gate_sc and gate_sc["score"] < HAIKU_GATE:
            gate_sc.update(model="haiku", hot=p.get("hot"), saw_image=bool(img), fast_lane=bool(p.get("_fast")),
                           latency_s=round(time.time() - row["ts"], 1) if row else None)
            db.update_candidate(cid, score=gate_sc, decision=f"skip:haiku-gate({gate_sc['score']})")
            return
        if not llm_budget_ok(1):          # gate passed (or unparseable: fail open) -> Sonnet needs its own call
            db.update_candidate(cid, decision="skip:llm-budget")
            return
        p["_pending"] = 1
    sc = await scorer.score(p, image=img)
    p["_pending"] = 0
    await note_llm_ok()
    if not sc:
        db.update_candidate(cid, decision="error:score")
        return
    sc["model"] = "sonnet"
    sc["fast_lane"] = bool(p.get("_fast"))
    sc["saw_image"] = bool(img)
    if img and sc.get("image_use") == "post":     # keep the post's own picture as the coin image (img is deleted after)
        sc["post_image"] = art.from_post(os.path.join(scorer.CLI_CWD, img), sc.get("ticker"))
    if gate_sc:
        sc["haiku_score"] = gate_sc["score"]
    sc["latency_s"] = round(time.time() - row["ts"], 1) if row else None   # capture -> scored
    sc["hot"] = p.get("hot")                                                # kept for /stats analysis
    # Theme v2 (theme.py): heat / saturation / corroboration / entity tag / category prior. Written to the score JSON
    # ("th"); changes the score or vetoes ONLY if a THEME_* env switch is set (all off by default).
    sc["th"] = theme.assess_scored(p, sc)
    th_pts, th_veto = theme.adjustment(sc["th"])
    if th_pts:
        sc["score_raw"] = sc["score"]
        sc["score"] = max(0, min(100, sc["score"] + th_pts))
    db.update_candidate(cid, score=sc)
    if th_veto:
        db.update_candidate(cid, decision=f"skip:{th_veto}")
        return

    rc = race.check(sc)
    db.update_candidate(cid, race_count=rc["count"])
    if sc["score"] >= config.min_score() and p.get("source") != "vamp":
        sc["eng"] = await engagement.fetch(p.get("id"))   # likes at card time (only for posts that may get a card)
        p["eng"] = sc["eng"]
        db.update_candidate(cid, score=sc)
        t = asyncio.create_task(_engagement_later(cid, p.get("id")))
        _score_tasks.add(t)
        t.add_done_callback(_score_tasks.discard)
    photo = None
    if config.MODE != "shadow" and sc["score"] >= config.MIN_SCORE and rc["ok"]:
        photo = art.coin_image(sc)       # free, local; used for the approval card + launch
    verdict = await gate.decide(p, sc, rc, cid, photo)
    db.update_candidate(cid, decision=verdict)
    if verdict.startswith(("approved", "auto")):
        await launch_approved(p, sc, rc, cid, photo)
    log.info("SCORE %3d %-7s %-22s race=%-3d @%s | %s", sc["score"], sc["ticker"], sc.get("name", "")[:22],
             rc["count"], p.get("handle"), sc.get("reason", "")[:70])


async def launch_approved(p: dict, sc: dict, rc: dict, cid: int, photo):
    """After an approval (or auto): one launch at a time, from re-check to record."""
    async with launch.LOCK:
        chk = await gate.recheck(p, sc)
        if chk:
            launch.drop_uri(cid)
            log.warning("approved but not launched (#%s): %s", cid, chk)
        verdict = chk or await launch.run(p, sc, rc, cid, photo)   # respects DRY_RUN (default: nothing is sent)
    db.update_candidate(cid, decision=verdict)
    if verdict.startswith(("error", "skip")):
        await tg_bot.alert(f"Launch #{cid} not done: {verdict}")
    # success: launch.run already sent the message with pump.fun links and sell buttons


async def process_manual(tweet_id: str, force: bool = False, image: str | None = None):
    """You pasted an X link in Telegram: read the post, score it with Sonnet (no triage, no Haiku gate), and send YOU
    an approval card. Your tap is the filter, so score/race/follower/age limits do not apply; caps, budget, the kill
    switch, the duplicate-name guard and the re-check after approval still do."""
    try:
        p = await manual.fetch_post(tweet_id)
        if not p:
            await tg_bot.alert(f"Could not read post {tweet_id}: deleted, private, or X's embed endpoint is down. Try again in a minute.")
            return
        cid = db.add_candidate("manual", f"manual:{tweet_id}:{int(time.time())}", p, p["text"], p["handle"], 0)
        p["_cid"], p["_t_capture"], p["_force"] = cid, time.time(), force
        db.usage_add("llm_calls", 1)                  # counted, but never blocked: you asked for this one
        img = await scorer.fetch_image(p)
        try:
            sc = await scorer.score(p, image=img)
            if not sc:
                db.update_candidate(cid, decision="error:score")
                await tg_bot.alert(f"The scorer returned nothing for {p['url']}. Try again.")
                return
            sc["model"], sc["manual"], sc["saw_image"] = "sonnet", True, bool(img)
            if img and sc.get("image_use") == "post":
                sc["post_image"] = art.from_post(os.path.join(scorer.CLI_CWD, img), sc.get("ticker"))
            if image and os.path.exists(image):       # YOUR picture (sent with the link) is the coin image, full stop
                sc["post_image"] = art.from_post(image, sc.get("ticker")) or sc.get("post_image")
                sc["custom_image"] = True
                p["_alt_photo"] = None
            elif img and sc.get("image_use") != "post":   # the scorer picked a mascot: keep the post's own picture as a choice on the card
                p["_alt_photo"] = art.from_post(os.path.join(scorer.CLI_CWD, img), sc.get("ticker"))
        finally:
            scorer.drop_image(img)
        sc["th"] = theme.assess_scored(p, sc)
        db.update_candidate(cid, score=sc)
        # Pasted post: only coins that are really the SAME thing count (same name/ticker or 2+ shared distinctive words,
        # last hour). A shared theme word like "christmas" does not: the card's Theme line still shows the crowd.
        rows, run = race.strict(sc, since=time.time() - 3600)
        rc = {"count": sum(1 for r in rows if r["ts"] >= time.time() - 600), "count60": len(rows), "ok": run is None,
              "why": f"runner exists: {run['symbol']} {run['vol_sol']} SOL/{run['buyers']} buyers" if run else "clear",
              "runner": run, "examples": [f"{r['symbol']}:{r['name']}" for r in rows[:5]]}
        db.update_candidate(cid, race_count=rc["count"])
        photo = art.coin_image(sc)
        verdict = await gate.decide(p, sc, rc, cid, photo)
        db.update_candidate(cid, decision=verdict)
        log.warning("MANUAL #%s %s ($%s) score %s -> %s", cid, sc.get("name"), sc.get("ticker"), sc["score"], verdict)
        if verdict.startswith(("approved", "auto")):
            await launch_approved(p, sc, rc, cid, p.get("_photo") or photo)
        elif verdict.startswith("shadow"):
            await tg_bot.alert(f"{sc.get('name')} (${sc.get('ticker')}) scored {sc['score']}, but the bot is not live (shadow mode): no card, nothing launched. /live first.")
        elif verdict.startswith("rejected"):
            pass                                       # you rejected it (or the card timed out): nothing more to say
        else:
            msg = f"{sc.get('name')} (${sc.get('ticker')}) scored {sc['score']}: not launched ({verdict})."
            if "race" in verdict or "not-first" in verdict:
                await tg_bot.offer_force(msg + f" Already out: {', '.join(rc['examples'][:5]) or 'a running copy'}.", tweet_id)
            else:
                await tg_bot.alert(msg)
    except scorer.ApiError as e:
        llm_refund(1)
        await tg_bot.alert(f"The scorer failed ({str(e)[:100]}). Try the link again in a minute.")
    except Exception:
        log.exception("manual post %s failed", tweet_id)
        await tg_bot.alert(f"Something broke handling post {tweet_id}; see main.log.")


async def _engagement_later(cid, tweet_id, at_age_s: int = 300):
    """Second look 5 min after the post, stored for learning which early numbers predict a post that takes off."""
    t0 = engagement.posted_at(tweet_id)
    if t0 is None:
        return
    await asyncio.sleep(max(0, t0 + at_age_s - time.time()))
    e = await engagement.fetch(tweet_id)
    row = db.conn().execute("SELECT score FROM candidates WHERE id=?", (cid,)).fetchone()
    if row and row["score"]:
        sc = json.loads(row["score"])
        sc["eng5"] = e
        db.update_candidate(cid, score=sc)


ENG_MARKS = {5: (300, 900), 30: (1800, 2700)}   # mark (min) -> accepted post age window in seconds


async def eng_track_loop():
    """Likes/replies for EVERY scored post at ~5 and ~30 min into eng_log (free embed endpoint, ~5 fetches/min).
    DB-driven so it survives restarts; a mark missed by more than the window is skipped, not recorded late."""
    while True:
        try:
            now = time.time()
            for mark, (lo, hi) in ENG_MARKS.items():
                rows = db.conn().execute(
                    "SELECT id, ext_id FROM candidates WHERE source='uxento' AND ts BETWEEN ? AND ? "
                    "AND json_extract(score,'$.score') IS NOT NULL "
                    "AND id NOT IN (SELECT candidate_id FROM eng_log WHERE mark=?)",
                    (now - hi, now - lo, mark)).fetchall()
                for r in rows:
                    e = await engagement.fetch(r["ext_id"])
                    if e:
                        db.conn().execute(
                            "INSERT OR IGNORE INTO eng_log(candidate_id, mark, likes, replies, age_s, ts) VALUES(?,?,?,?,?,?)",
                            (r["id"], mark, e["likes"], e["replies"], e["age_s"], time.time()))
                    await asyncio.sleep(0.4)
        except Exception:
            log.exception("eng_track failed")
        await asyncio.sleep(60)


async def shadow_eval_loop():
    """For candidates scoring >= SHADOW_EVAL_MIN_SCORE and older than 1h: record coins others launched on the
    narrative from 10 min before the post to 60 min after, with their peak mcap / volume / buyers (min_after
    shows how fast copies appeared and how fast they ran)."""
    while True:
        try:
            now = time.time()
            rows = db.conn().execute(
                "SELECT id, ts, score FROM candidates WHERE ts < ? AND json_extract(score,'$.score') >= ? "
                "AND id NOT IN (SELECT candidate_id FROM shadow_eval)",
                (now - 3600, config.SHADOW_EVAL_MIN_SCORE)).fetchall()
            for r in rows:
                sc = json.loads(r["score"])
                others = race.count(sc, since=r["ts"] - 600, until=r["ts"] + 3600)
                info = []
                for o in others:
                    st = db.conn().execute("SELECT * FROM coin_stats WHERE mint=?", (o["mint"],)).fetchone()
                    info.append({"mint": o["mint"], "sym": o["symbol"], "name": o["name"], "mcap0_sol": o["mcap0_sol"],
                                 "dev_buy_sol": o["initial_buy_sol"], "min_after": round((o["ts"] - r["ts"]) / 60, 1),
                                 # from the PumpApi trade stream (None if the coin predates this run)
                                 "peak_mcap_sol": st["peak_mcap_sol"] if st else None,
                                 "vol_sol": st["vol_sol"] if st else None,
                                 "vol_first15_sol": st["vol_sol_first15"] if st else None,
                                 "buyers": st["buyers"] if st else None,
                                 "dev_sold_sol": st["dev_sold_sol"] if st else None})
                db.conn().execute("INSERT OR REPLACE INTO shadow_eval(candidate_id, others, ts) VALUES(?,?,?)",
                                  (r["id"], json.dumps(info), now))
        except Exception:
            log.exception("shadow_eval failed")
        await asyncio.sleep(600)


FEED_SILENT_S = int(os.getenv("FEED_SILENT_S", "600"))      # no Uxento post for this long = capture tab is down
DAILY_REPORT_HOUR = int(os.getenv("DAILY_REPORT_HOUR", "9"))   # local hour for the daily Telegram summary
AUTO_OPEN_UXENTO = os.getenv("AUTO_OPEN_UXENTO", "true").lower() != "false"
UXENTO_URL = os.getenv("UXENTO_URL", "https://app.uxento.io/aio")
CHROME_PATH = os.getenv("CHROME_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe")


def open_uxento_tab() -> bool:
    """Open the Uxento feed in the user's Chrome (new tab in the running window, or starts Chrome). The capture
    extension then posts to us again. A duplicate tab is harmless: posts are de-duplicated by id."""
    if not AUTO_OPEN_UXENTO or not os.path.exists(CHROME_PATH):
        return False
    try:
        import subprocess
        subprocess.Popen([CHROME_PATH, UXENTO_URL], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        log.exception("could not open the Uxento tab")
        return False


async def health_loop():
    """Unattended running: tell the user (once per problem, and on recovery) when the Uxento capture or the chain
    stream goes quiet or the daily LLM budget runs out, and send one summary a day."""
    down = {"feed": False, "chain": False}
    budget_day = report_day = ""
    while True:
        await asyncio.sleep(60)
        try:
            now = time.time()
            today = time.strftime("%Y-%m-%d")
            r = db.conn().execute("SELECT MAX(ts) FROM candidates WHERE source='uxento'").fetchone()
            feed_age = now - (r[0] or now)
            if feed_age > FEED_SILENT_S and not down["feed"]:
                down["feed"] = True
                opened = open_uxento_tab()
                await tg_bot.alert(f"Uxento feed SILENT for {feed_age / 60:.0f} min. "
                                   + ("I opened a new Uxento tab in Chrome; if it shows a login page, sign in. "
                                      if opened else "Is the Uxento tab open in Chrome with the capture extension on? ")
                                   + "You'll get 'feed is back' when posts arrive again.")
            elif feed_age <= FEED_SILENT_S and down["feed"]:
                down["feed"] = False
                await tg_bot.alert("Uxento feed is back.")
            chain_age = now - (ingest_chain.bw.get("last_msg") or now)
            if config.PUMPAPI_LIVE and chain_age > 300 and not down["chain"]:
                down["chain"] = True
                await tg_bot.alert(f"PumpApi chain stream SILENT for {chain_age / 60:.0f} min (race checks are blind).")
            elif chain_age <= 300 and down["chain"]:
                down["chain"] = False
                await tg_bot.alert("PumpApi chain stream is back.")
            if db.usage_get("llm_calls") >= MAX_LLM_CALLS_PER_DAY and budget_day != today:
                budget_day = today
                await tg_bot.alert(f"Daily LLM budget used up ({MAX_LLM_CALLS_PER_DAY} calls): no scoring until midnight.")
            if time.localtime().tm_hour == DAILY_REPORT_HOUR and report_day != today:
                report_day = today
                await tg_bot.alert("Daily summary\n" + tg_bot.status_text())
        except Exception:
            log.exception("health check failed")


async def edge_loop():
    """Every 30 min: if the picks have proven better than chance, offer AUTO mode on Telegram (a button, never automatic)."""
    while True:
        await asyncio.sleep(1800)
        try:
            await tg_bot.offer_auto_if_proven()
        except Exception:
            log.exception("edge check failed")


async def worker(q: asyncio.Queue):
    while True:
        p = await q.get()
        try:
            await process(p)
            api_failures["n"] = 0
        except scorer.ApiError:
            # billing/auth/outage: record it, and back off so we don't hammer the API
            db.update_candidate(p["_cid"], decision="error:api")
            api_failures["n"] += 1
            if api_failures["n"] >= 3:
                log.error("API failing repeatedly (check Anthropic credits/key). Pausing 120s.")
                await asyncio.sleep(120)
        except Exception:
            log.exception("process failed for #%s", p.get("_cid"))
            db.update_candidate(p["_cid"], decision="error:exception")   # never leave a row silently undecided


REQUEUE_MAX_AGE_S = 600   # older than this, a post is too stale to launch on: just mark it


def requeue_unprocessed(q: asyncio.Queue) -> int:
    """The queue lives in memory: a restart used to drop every candidate not yet decided (26 of 217 rows).
    Fresh ones go back in the queue; stale ones get a decision so they stop looking 'in progress'."""
    rows = db.conn().execute("SELECT id, raw, ts FROM candidates WHERE decision IS NULL").fetchall()
    n = 0
    for r in rows:
        if time.time() - r["ts"] > REQUEUE_MAX_AGE_S:
            db.update_candidate(r["id"], decision="skip:stale-after-restart")
            continue
        try:
            p = json.loads(r["raw"])
        except (TypeError, json.JSONDecodeError):
            db.update_candidate(r["id"], decision="error:bad-raw")
            continue
        p["_cid"] = r["id"]
        q.put_nowait(p)
        n += 1
    if rows:
        log.info("restart: requeued %d undecided candidates, marked %d stale", n, len(rows) - n)
    return n


async def main():
    tg_bot.manual_handler = process_manual         # Telegram link -> manual lane
    q: asyncio.Queue = asyncio.Queue()
    requeue_unprocessed(q)
    await server.start(q)
    log.info("MODE=%s DRY_RUN=%s MIN_SCORE=%s SHADOW_MIN_SCORE=%s (%s)", config.MODE, config.DRY_RUN, config.MIN_SCORE,
             config.SHADOW_MIN_SCORE, "nothing is sent: shadow mode" if config.MODE == "shadow"
             else "nothing is sent: DRY_RUN simulates launches" if config.DRY_RUN else "LIVE: launches spend real SOL")
    if db.get_setting("killed", "0") == "1" and config.MODE != "shadow":
        log.warning("kill switch was tripped earlier: starting in SHADOW regardless of .env (use /mode to resume)")
        config.MODE = "shadow"
    elif db.get_setting("live_run", "0") == "1" and db.get_setting("killed", "0") != "1":
        config.DRY_RUN, config.MODE = False, "approve"      # /live survives a restart; /stop clears it
        log.warning("LIVE restored from the /live setting: DRY_RUN=False MODE=approve")
    # posts that were being retried when the process stopped go back to the retry queue
    db.conn().execute("UPDATE candidates SET decision=? WHERE decision='retry:inflight'", (RETRY_DECISION,))
    theme.init_table()
    await asyncio.to_thread(theme.load)
    if not config.VAMP_ENABLED:
        log.info("vamp lane OFF (VAMP_ENABLED=false)")
    await asyncio.gather(triage_loop(), triage_loop(), ingest_chain.run(), *([vamp.run(q)] if config.VAMP_ENABLED else []), tg_bot.run(), exits.run(), shadow_eval_loop(), eng_track_loop(), edge_loop(), health_loop(), retry_loop(),
                         *(worker(q) for _ in range(3)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    import atexit
    atexit.register(lambda: log.warning("main.py exiting (normal shutdown or uncaught error above)"))
    try:
        asyncio.run(main())
    except BaseException:
        log.exception("main.py stopped by an uncaught error")
        raise
