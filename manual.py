"""Manual lane: paste an X post link into Telegram, the pipeline builds the coin card, you tap Approve.
Reads the post from X's public embed endpoint (free, no key; the one embedded tweets use). Only status links on
x.com / twitter.com are accepted and only the numeric post id is used, so nothing else from the message is fetched."""
import asyncio
import html
import json
import logging
import re
import time

import aiohttp

import engagement

log = logging.getLogger("manual")
URL_RE = re.compile(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/(?:[A-Za-z0-9_]{1,15}|i(?:/web)?)/status/(\d{5,25})", re.I)
TCO = re.compile(r"https?://t\.co/\w+")


def find_post_id(text: str | None) -> str | None:
    m = URL_RE.search(text or "")
    return m.group(1) if m else None


def parse_tweet(j: dict, tweet_id: str) -> dict | None:
    """Embed JSON -> the post dict the pipeline uses (same keys the Uxento feed gives, source='manual')."""
    if not isinstance(j, dict) or not j.get("user") or "text" not in j:
        return None
    handle = j["user"].get("screen_name") or ""
    text = html.unescape(TCO.sub("", j.get("text") or "")).strip()
    media, has_video = [], False
    for m in j.get("mediaDetails") or []:
        u = m.get("media_url_https")
        if u:
            media.append(u)
        if m.get("type") in ("video", "animated_gif"):
            has_video = True
    q = j.get("quoted_tweet")
    qh = (q.get("user") or {}).get("screen_name") if isinstance(q, dict) else None
    if isinstance(q, dict) and q.get("text"):
        text += f"\n[quoting @{qh}: {html.unescape(TCO.sub('', q['text'])).strip()[:300]}]"
    t0 = engagement.posted_at(tweet_id)
    likes = int(j.get("favorite_count") or 0)
    age = max(time.time() - t0, 1.0) if t0 else 0
    return {"id": str(tweet_id), "url": f"https://x.com/{handle}/status/{tweet_id}", "handle": handle,
            "author": j["user"].get("name") or handle, "followers": 0, "kind": "quote" if q else "post",
            "quoted_handle": qh, "media": media, "has_video": has_video, "text": text,
            "verified": bool(j["user"].get("is_blue_verified") or j["user"].get("verified")), "source": "manual",
            "eng": {"likes": likes, "replies": int(j.get("conversation_count") or 0), "age_s": round(age),
                    "likes_per_min": round(likes / (age / 60), 1) if age else 0.0}}


async def fetch_post(tweet_id: str) -> dict | None:
    for attempt in range(2):
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(engagement.URL, params={"id": str(tweet_id), "token": "a"},
                                 timeout=aiohttp.ClientTimeout(total=8)) as r:
                    body = await r.text()
                    if r.status != 200 or not body.strip().startswith("{"):
                        raise RuntimeError(f"http {r.status}")
            return parse_tweet(json.loads(body), tweet_id)
        except Exception as e:
            log.warning("manual fetch failed (try %d): %s", attempt + 1, str(e)[:80])
            if attempt == 0:
                await asyncio.sleep(1)
    return None
