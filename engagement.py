"""Tweet engagement (likes, replies) from X's public embed endpoint (no key, free; the one embedded tweets use).
It has no view counts. Undocumented: used sparingly (only posts that reach the approval-card stage),
5s timeout, retry once, never raises. Post time comes from the tweet id itself (X ids are Snowflakes)."""
import asyncio
import logging
import time

import aiohttp

log = logging.getLogger("engagement")
URL = "https://cdn.syndication.twimg.com/tweet-result"
X_EPOCH_MS = 1288834974657


def posted_at(tweet_id) -> float | None:
    try:
        return ((int(tweet_id) >> 22) + X_EPOCH_MS) / 1000
    except (TypeError, ValueError):
        return None


async def fetch(tweet_id) -> dict | None:
    """{'likes', 'replies', 'age_s', 'likes_per_min'} or None."""
    t0 = posted_at(tweet_id)
    if t0 is None:
        return None
    for attempt in range(2):
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(URL, params={"id": str(tweet_id), "token": "a"},
                                 timeout=aiohttp.ClientTimeout(total=5)) as r:
                    if r.status != 200:
                        raise RuntimeError(f"http {r.status}")
                    j = await r.json(content_type=None)
            age = max(time.time() - t0, 1.0)
            likes = int(j.get("favorite_count") or 0)
            return {"likes": likes, "replies": int(j.get("conversation_count") or 0), "age_s": round(age),
                    "likes_per_min": round(likes / (age / 60), 1)}
        except Exception as e:
            log.warning("engagement fetch failed (try %d): %s", attempt + 1, str(e)[:80])
            if attempt == 0:
                await asyncio.sleep(1)
    return None


def text(e: dict | None) -> str:
    if not e:
        return "engagement: n/a"
    return f"likes {e['likes']}, replies {e['replies']} at {e['age_s']}s old ({e['likes_per_min']}/min)"
