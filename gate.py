"""Gate: thresholds, daily caps, kill switch, and the MODE switch (shadow | approve | auto).
Returns a decision string for the candidates table. It never launches anything itself: step 6's launch.py
is called by main only for decisions that start with 'approved' or 'auto'."""
import logging
import os
import time

import config
import db
import tg_bot
import engagement

log = logging.getLogger("gate")


def _today_start() -> float:
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def launches_today() -> int:
    """Real (non dry-run) launches today."""
    return db.conn().execute("SELECT COUNT(*) FROM launches WHERE dry_run=0 AND COALESCE(status,'ok')!='failed' AND ts>=?", (_today_start(),)).fetchone()[0]


def spend_today() -> float:
    """SOL committed today: dev buys plus the create cost of each real launch (the budget ignored the create cost before,
    which a launch without a dev buy would have made unlimited)."""
    r = db.conn().execute(
        "SELECT COALESCE(SUM(dev_buy_sol),0), COALESCE(SUM(dev_buy_sol <= 0),0), COUNT(*) FROM launches WHERE dry_run=0 AND COALESCE(status,'ok')!='failed' AND ts>=?",
        (_today_start(),)).fetchone()
    return r[0] + r[1] * config.CREATE_COST_NO_DEV_SOL + (r[2] - r[1]) * config.create_cost(0.001)


def net_pnl_today() -> float:
    r = db.conn().execute("SELECT net FROM daily_pnl WHERE day=?", (time.strftime("%Y-%m-%d"),)).fetchone()
    return r[0] if r else 0.0


def failed_tx_streak() -> int:
    rows = db.conn().execute("SELECT ok FROM txs ORDER BY id DESC LIMIT 3").fetchall()
    return len(rows) if len(rows) == 3 and all(r[0] == 0 for r in rows) else 0


def already_launched(sc: dict, hours: int = 24) -> bool:
    """Two posts about the same thing must not become two launches (each costs rent + dev buy).
    Counts dry runs too, so a dry-run test shows the guard working."""
    t, n = db.norm(sc.get("ticker")), db.norm(sc.get("name"))
    for r in db.conn().execute("SELECT name, ticker FROM launches WHERE COALESCE(status,'ok')!='failed' AND ts > ?", (time.time() - hours * 3600,)):
        if (t and db.norm(r["ticker"]) == t) or (n and db.norm(r["name"]) == n):
            return True
    return False


async def trip_kill(reason: str):
    """Kill switch: force shadow mode, remember it across restarts, tell the user."""
    config.MODE = "shadow"
    db.set_setting("killed", "1")
    tg_bot.reject_all_pending()
    log.error("KILL SWITCH: %s", reason)
    await tg_bot.alert(f"KILL SWITCH tripped: {reason}\nMode is now SHADOW. Use /mode approve to resume.")


CREATE_COST_SOL = 0.0052   # median create cost measured in the replay back-test


def loss_stop_status() -> dict:
    """Running result of REAL launches since the last loss-stop reset, counting only launches old enough
    (LOSS_STOP_MATURE_H) for their volume to be mostly final. Estimate, conservative: income = 0.30% creator fee
    on stream volume; cost = create cost + the whole dev buy (dev-buy resale is not counted)."""
    c = db.conn()
    since = float(db.get_setting("loss_stop_since", "0"))
    rows = c.execute("SELECT l.mint, l.dev_buy_sol, s.vol_sol FROM launches l LEFT JOIN coin_stats s USING(mint) "
                     "WHERE l.dry_run=0 AND COALESCE(l.status,'ok')!='failed' AND l.ts>=? AND l.ts<=?",
                     (since, time.time() - config.LOSS_STOP_MATURE_H * 3600)).fetchall()
    nets = [0.003 * (r["vol_sol"] or 0) - config.create_cost(r["dev_buy_sol"] or 0) - (r["dev_buy_sol"] or 0) for r in rows]
    return {"n": len(nets), "net": sum(nets), "paid_back": sum(x > 0 for x in nets)}


async def check_kill() -> bool:
    if config.MODE == "shadow":
        return False
    ls = loss_stop_status()
    if ls["n"] >= config.LOSS_STOP_MIN_LAUNCHES and ls["net"] < -config.LOSS_STOP_SOL:
        db.set_setting("loss_stop_since", time.time())   # after you resume, only new launches count
        await trip_kill(f"LOSS STOP: {ls['n']} live launches estimated at {ls['net']:+.4f} SOL "
                        f"({ls['paid_back']} paid back), worse than -{config.LOSS_STOP_SOL} SOL")
        return True
    if net_pnl_today() < -config.DAILY_SOL_BUDGET:
        await trip_kill(f"net loss today {net_pnl_today():.4f} SOL exceeds budget {config.DAILY_SOL_BUDGET} SOL")
        return True
    if failed_tx_streak():
        await trip_kill("3 failed transactions in a row")
        return True
    return False


def card_text(p, sc, rc, cid) -> str:
    ex = ", ".join(rc.get("examples", [])[:3]) or "none"
    dv = p["_dev"] if p.get("_dev") is not None else config.next_dev_buy()
    man = p.get("source") == "manual"
    head = (f"{'MANUAL (your link) | ' if man else ''}{sc.get('name')} (${sc.get('ticker')}) | score {sc['score']} | #{cid}\n"
            f"Dev buy {dv} SOL{' (alternating)' if config.alternate_on() else ''} | DRY_RUN={config.DRY_RUN} | auto-rejects in {120 if man else 60}s\n")
    t = (
         f"WHAT IT IS: {str(sc.get('narrative') or sc.get('description') or '')[:220]}\n"
         f"POST @{p.get('handle')}: {' '.join(str(p.get('text') or '').split())[:180]}\n"
         f"Picture: {'YOUR picture' if sc.get('custom_image') else 'the post image' if sc.get('post_image') else 'generated'}"
         f"{(' (' + str(sc.get('image_reason'))[:80] + ')') if sc.get('image_reason') else ''}\n"
         f"mascot {sc.get('mascot')} / ticker {sc.get('ticker_fit')} / viral {sc.get('virality')} / "
         f"legs {sc.get('legs')} / timing {sc.get('timing')}\n"
         f"Race: {rc['count']} similar coins in last 10 min ({ex})\n"
         + (f"SPREADING: '{p['hot']['word']}' from {p['hot']['authors']} accounts in {p['hot']['minutes']} min\n" if p.get("hot") else "")
         + (f"Theme: {sc['th']['state']} ({sc['th']['n30']} coins/30m, {sc['th']['runners']} ran earlier), "
            f"{sc['th']['corr']} other accounts posting it, tag {sc['th'].get('entity') or '-'} / {sc['th'].get('category') or '-'}\n"
            if sc.get("th") else "")
         + f"X: {engagement.text(p.get('eng'))}\n"
         + f"Source: {p.get('url')} {('@' + p['handle']) if p.get('handle') else '[vamp]'}\n"
         f"Why: {str(sc.get('reason', ''))[:300]}\n"
         f"Desc: {str(sc.get('description', ''))[:200]}\n"
         )
    return head + t[:1000 - len(head)]


async def decide(p: dict, sc: dict, rc: dict, cid: int, photo_path: str | None = None) -> str:
    mode = config.MODE
    pre = "shadow" if mode == "shadow" else "skip"
    manual = p.get("source") == "manual"      # you pasted the link: your call on the score, follower and age limits
    force = manual and bool(p.get("_force"))  # ...but the "did anyone launch it first" check stays unless you wrote "force"
    if sc["score"] < config.min_score() and not manual:
        return f"{pre}:below-min"
    if not rc["ok"] and not force:
        return f"{pre}:race-skip({rc['why']})"
    if manual and not force and rc.get("count60", rc["count"]) > config.APPROVE_MAX_RACE:
        return f"{pre}:not-first({rc.get('count60', rc['count'])} similar coins in the last hour)"
    if already_launched(sc):
        return f"{pre}:already-launched"
    if p.get("source") not in ("vamp", "manual"):
        if int(p.get("followers") or 0) < config.APPROVE_MIN_FOLLOWERS:
            return f"{pre}:small-account"
        if rc["count"] > config.APPROVE_MAX_RACE:
            return f"{pre}:not-first({rc['count']} copies)"
        age = time.time() - (p.get("_t_capture") or time.time())
        if age > config.APPROVE_MAX_POST_AGE_S:
            return f"{pre}:too-old({age:.0f}s)"
    if mode == "shadow":
        return "shadow:manual-not-live" if manual else "shadow:would-launch"
    # ---- live modes: hard caps + kill switch ----
    if await check_kill():
        return "shadow:would-launch(kill-switch)"
    if launches_today() >= config.MAX_LAUNCHES_PER_DAY:
        return "skip:max-launches"
    nd = config.next_dev_buy()
    p["_dev"] = nd                      # the dev buy the card shows is the one the launch uses
    if spend_today() + nd + config.create_cost(nd) > config.DAILY_SOL_BUDGET:
        return "skip:budget"
    if mode == "auto" and not manual:
        return "auto:launch-pending"
    if mode in ("approve", "auto"):            # a manual post always gets a card, even in auto mode
        if not tg_bot.enabled():
            return "skip:no-telegram"
        import launch
        launch.prefetch_uri(cid, sc, p, photo_path)      # IPFS upload runs while the card is open
        alt = p.get("_alt_photo") if manual and p.get("_alt_photo") and os.path.exists(p["_alt_photo"]) else None
        outcome = await tg_bot.ask(cid, card_text(p, sc, rc, cid), photo_path, timeout=120 if manual else 60,
                                   alt_photo=alt)    # approved|approved_alt|rejected|timeout
        if outcome == "approved_alt":                 # you chose the post's own picture: upload that one instead
            launch.drop_uri(cid)
            sc["post_image"], p["_photo"] = alt, alt
            launch.prefetch_uri(cid, sc, p, alt)
            return "approved:launch-pending(post-picture)"
        if outcome != "approved":
            launch.drop_uri(cid)
        return "approved:launch-pending" if outcome == "approved" else f"rejected:{outcome}"
    return "skip:unknown-mode"


async def recheck(p: dict, sc: dict) -> str | None:
    """Called under launch.LOCK right after approval: everything that may have changed during the card wait and the
    other launches running in parallel. Returns a skip reason, or None when the launch may go ahead."""
    import race
    if config.MODE == "shadow":
        return "skip:mode-changed"
    if await check_kill():
        return "skip:kill-switch"
    if already_launched(sc):
        return "skip:already-launched"
    if launches_today() >= config.MAX_LAUNCHES_PER_DAY:
        return "skip:max-launches"
    dev = p["_dev"] if p.get("_dev") is not None else config.next_dev_buy()
    if spend_today() + dev + config.create_cost(dev) > config.DAILY_SOL_BUDGET:
        return "skip:budget"
    if p.get("source") not in ("vamp", "manual"):
        rc = race.check(sc)
        if not rc["ok"]:
            return f"skip:race({rc['why']})"
        if rc["count"] > config.APPROVE_MAX_RACE:
            return f"skip:not-first({rc['count']} copies)"
        age = time.time() - (p.get("_t_capture") or time.time())
        if age > config.APPROVE_MAX_POST_AGE_S + 90:       # the card wait is up to 60 s, plus upload slack
            return f"skip:too-old-after-approval({age:.0f}s)"
    return None
