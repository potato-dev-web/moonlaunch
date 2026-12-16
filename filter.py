"""Cheap rules, no LLM. Goal: drop ~95% before any model sees a post."""
import re
import time

import db

HIGH_FOLLOWERS = 100_000
FLAGGED_HANDLES: set[str] = set()  # lowercase handles you always want through; edit freely
# Grok Bot + news/politics/finance-headline accounts that never produced a kept post (also turned off in Uxento's
# Feed Accounts on 2026-12-15; this list is the backup in case the Uxento tab still uses its old account list)
IGNORE_HANDLES = {h.lower() for h in (
    "bot", "CGTNEurope", "DailyMail", "Daily_MailUS", "CNNnews18", "Reuters", "FoxNews", "Newsweek", "CBSNews",
    "HuffPost", "firstpost", "people", "AFpost", "Breaking911", "MarioNawfal", "FirstSquawk", "financialjuice",
    "DeItaone", "zerohedge", "leadlagreport", "business", "Kalshi", "Cointelegraph", "WhiteHouse", "RapidResponse47",
    "RepNancyMace", "EricLDaugh", "TRobinsonNewEra", "BestBuySupport")}

# --- drop rules --------------------------------------------------------------
CEX = re.compile(r"\b(upbit|bithumb|binance|coinbase|okx|bybit|kraken|kucoin|robinhood|gate\.io|bitget|mexc)\b.{0,60}\b(list|lists|listing|listed|delist|perp|futures)\b", re.I | re.S)
PRICE = re.compile(r"(\bprice (target|prediction|analysis)\b|\b(all[- ]time high|ath)\b|\bbreaks? \$?\d|\bliquidat|\bsupport at\b|\bresistance\b|\bTA\b|\bbull(ish)? flag\b|\bPPI\b|\bCPI\b|\bFOMC\b)", re.I)
CONTRACT = re.compile(r"(\b0x[a-fA-F0-9]{40}\b|\b[1-9A-HJ-NP-Za-km-z]{32,44}\b|\b\w{30,}pump\b)")
TRAGEDY = re.compile(r"\b(died|dies|dead|death|killed|kills|murder\w*|shot dead|fatally|shooting|stabbed|funeral|passed away|rip|tragedy|tragic|victims?|massacre|suicide|terror\w*|bombing|crash(ed)? (kill|that)|drown\w*|overdose)\b", re.I)
# Real children only. "33-year-old problem", "minor issue" and "baby pengu" are not minors (false drops seen in data).
MINORS = re.compile(r"\b((\d{1,2}|\w+teen)[- ]year[- ]old (girl|boy|kid|child|son|daughter|student)|child(ren)?|kids?|toddlers?|schoolgirls?|schoolboys?|teen(ager)?s?|minors|underage|baby (girl|boy)|infants?)\b", re.I)
POLITICS = re.compile(r"\b(election|senate|congress|parliament|democrat\w*|republican\w*|labour party|tory|tories|conservative party|prime minister|sanction\w*|ukraine|gaza|israel|hamas|putin|zelensky|kremlin|nato|g20|impeach\w*|trump administration|white house|partisan|woke)\b", re.I)
SCAM = re.compile(r"(\bairdrop\b|\bgiveaway\b|\bdm me\b|guaranteed|\bsend \d+ (sol|eth|btc)\b|double your|\bfree (money|crypto)\b|whitelist|\bclaim (now|your)\b|connect (your )?wallet)", re.I)

VISUAL_URL = re.compile(r"(twimg\.com/(media|amplify_video|ext_tw_video|tweet_video)|\.(jpg|jpeg|png|gif|webp|mp4)(\?|$))", re.I)


def visual_media(p) -> list[str]:
    return [u for u in p.get("media", []) if VISUAL_URL.search(u)]


def _tokens(text: str) -> set[str]:
    """Distinctive tokens: hashtags, $tickers, ALLCAPS or Capitalized words >=4 chars."""
    out = set()
    for w in re.findall(r"[#$]?[A-Za-z][A-Za-z0-9']{3,}", text):
        if w[0] in "#$" or w.isupper() or w[0].isupper():
            out.add(w.lower())
    return out


def _seen_tokens_24h() -> set[str]:
    rows = db.conn().execute("SELECT text FROM candidates WHERE ts > ?", (time.time() - 86400,)).fetchall()
    seen = set()
    for (t,) in rows:
        seen |= _tokens(t or "")
    return seen


def new_phrase(p) -> bool:
    """A distinctive token that appears in no OTHER post of the last 24h."""
    mine = _tokens(p.get("text", ""))
    if not mine:
        return False
    rows = db.conn().execute(
        "SELECT text FROM candidates WHERE ts > ? AND id != ?", (time.time() - 86400, p.get("_cid", -1))
    ).fetchall()
    seen = set()
    for (t,) in rows:
        seen |= _tokens(t or "")
    return bool(mine - seen)


def check(p: dict) -> tuple[bool, str]:
    """Return (keep, reason)."""
    if p.get("source") == "vamp":  # already passed the volume/dev-dump rules in vamp.py
        return True, "vamp with real volume"
    text = (p.get("text") or "").strip()
    handle = (p.get("handle") or "").lower()
    kind = p.get("kind", "post")

    # ---- hard drops ----
    if handle in IGNORE_HANDLES:
        return False, "ignored handle"
    if not text and not visual_media(p):
        return False, "empty"
    if CEX.search(text):
        return False, "cex/listing"
    if CONTRACT.search(text):
        return False, "contract address/shill"
    if SCAM.search(text):
        return False, "scam-ish"
    if TRAGEDY.search(text):
        return False, "death/tragedy"
    if MINORS.search(text):
        return False, "minors"
    if POLITICS.search(text):
        return False, "politics"
    if PRICE.search(text):
        return False, "price/macro talk"
    if kind == "reply" and not visual_media(p) and len(text) < 60:
        return False, "reply without context"

    # ---- keeps (any) ----
    vis = visual_media(p)
    followers = int(p.get("followers") or 0)
    if handle in FLAGGED_HANDLES:
        return True, "flagged account"
    if followers >= HIGH_FOLLOWERS and (vis or p.get("has_video")):
        return True, "high-follower + visual"
    if kind in ("quote", "repost") and vis:
        return True, "quote/repost of visual"
    if p.get("hot"):
        return True, f"spreading: {p['hot']['word']} x{p['hot']['authors']} accounts"
    if new_phrase(p) and (vis or followers >= 20_000):
        return True, "new phrase"
    return False, "no keep rule"
