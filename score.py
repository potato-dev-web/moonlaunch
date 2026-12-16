"""Haiku triage -> Sonnet score. Strict JSON in/out."""
import asyncio
import json
import logging
import os
import re
import shutil
import time

from anthropic import AsyncAnthropic

import config
import db

log = logging.getLogger("score")
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"

# max_retries=1 -> retry once; explicit timeout on every call.
client = AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY or "unused", timeout=30.0, max_retries=0)

TRIAGE_SYSTEM = """You triage social posts for a meme-coin launcher. Decide if a post could become a funny,
repostable meme coin (one clear mascot, phrase, or visual). Answer ONLY with JSON:
{"keep": true|false, "reason": "<max 15 words>"}
keep=false for: generic news, price talk, exchange listings, politics/partisan drama, tragedies or deaths,
real minors, scams, plain announcements, replies without context, anything with no mascot/phrase."""

# Looser triage (TRIAGE_LOOSE=true): the rule filter already drops politics/tragedy/minors/price talk/listings/scams, and
# the 400-post A/B showed strict triage does not pick out copied posts, so keep anything with a nameable hook and let
# the Haiku score gate decide. Default off until shadow-tested.
TRIAGE_LOOSE_SYSTEM = """You triage social posts for a meme-coin launcher. Keep a post if it has ANY nameable hook a
trader could build a coin on: an animal, creature, character, object, catchphrase, meme format, odd/viral moment, or a
striking picture. When unsure, keep it: a later step scores it properly. Answer ONLY with JSON:
{"keep": true|false, "reason": "<max 15 words>"}
keep=false only for: posts with no hook at all (plain announcements, dry news, price talk, exchange listings),
partisan politics, tragedies or deaths, real minors, scams, replies that make no sense alone."""
TRIAGE_LOOSE = os.getenv("TRIAGE_LOOSE", "false").lower() == "true"
if TRIAGE_LOOSE:
    TRIAGE_SYSTEM = TRIAGE_LOOSE_SYSTEM

SCORE_SYSTEM = """You score a social post as a pump.fun meme-coin narrative. Answer with STRICT JSON only, no prose:
{"score":0-100,"mascot":0-10,"ticker_fit":0-10,"virality":0-10,"legs":0-10,"timing":0-10,
 "name":"","ticker":"","narrative":"","caption":"","image_use":"post|generate","image_reason":"",
 "description":"","emoji":"","reason":"","theme":"","category":""}
Rubric: one clear mascot or phrase; ticker <= 6 chars, obvious and funny; would crypto Twitter repost it;
will it still matter in 6 hours; fits the current meta. Penalize generic, news-only or saturated narratives.
Rules: never use real people's names/likeness for the mascot, no minors, no tragedies, no copyrighted
characters. The description must be short and must not claim the source author endorses the coin.
A trader seeing only the coin's picture and name must understand what they are buying. So:
- name: what people would naturally call it: the mascot's or the phrase's own name, 1-4 plain words (one word when it
  fits). Title Case, never ALL CAPS; no digits, no symbols or punctuation. No puns you invented.
- ticker: 4-6 letters when possible (back-test of 8.7k coins: 4-6 letter tickers ran about twice as often as 1-3 letters).
- narrative: ONE plain, literal sentence a trader understands without opening the post: what happened, and what the
  mascot or phrase is. No jokes.
- caption: max 4 words, a literal label of what the picture shows (e.g. "THINKING GORILLA"). No jokes, no puns.
- Never try to be funny yourself: invented jokes read as corny. Humor is fine only when it comes from the post itself.
- image_use: the coin's picture should be the post's own image (a video frame for videos): traders recognise the
  picture they just saw. Say "post" whenever the image shows what the narrative is about. Logos, brands, known
  characters, memes and screenshots are all fine. Say "generate" ONLY if the image shows an identifiable real person
  (a photo of a real human, any age), a child, gore or a tragedy, or it is blank/unrelated. image_reason: max 12 words.
- theme: the underlying story or entity as a lowercase slug of 1-3 words joined by hyphens (e.g. "jensen-nvidia",
  "siku-polar-bear"). Every post about the same story must get the SAME slug, so name the story itself, not this post's wording.
- category: exactly one of: animal, tech-ai, celebrity, sports, gaming-anime, meme-format, crypto-native, food-object,
  brand, world-news, other.
- description: the coin's pump.fun blurb. ONE short punchy line, 60-110 characters, in meme voice and matching the
  narrative (the joke, the mascot, the vibe). No hashtags, no links, no "meme coin based on..." filler, no claim that
  anyone endorses it, no promises about price. Example: "he stared into the void and the void bought".
- emoji: ONE standard emoji showing the mascot itself (the creature/object), used when we generate the picture;
  never a flag, never a face meant to depict a real person.
  Pick it from the SUBJECT of the post (an animal, object, food, the joke itself), never a generic media icon
  (film strip, camera, clapperboard, TV) just because the post is a video or GIF.
score should reflect the weighted sub-scores honestly; most posts deserve < 60."""

def clean_name(name, ticker: str = "") -> str:
    """Name shape rules from the 16 Dec back-test of 8.7k organic coins (backtest/name_features.py): ALL-CAPS names ran 0.7% vs 4.3%,
    names with digits 0.6% vs 4.1%, names with punctuation 0.8% vs 3.7%. So: Title Case, digit/symbol words dropped
    (kept only if nothing else is left)."""
    n = re.sub(r"^[^\w]+", "", str(name or "")).strip()
    words = [w for w in n.split() if not re.search(r"\d", w)]
    cleaned = re.sub(r"[^\w\s'-]", "", " ".join(words)).strip()
    if cleaned:
        n = cleaned
    if n.isupper() and len(n) > 1:
        n = n.title()
    return n[:32] or ticker


CATEGORIES = ("animal", "tech-ai", "celebrity", "sports", "gaming-anime", "meme-format", "crypto-native", "food-object",
              "brand", "world-news", "other")
_JSON = re.compile(r"\{.*\}", re.S)


def _parse(text: str) -> dict | None:
    m = _JSON.search(text or "")
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


_TRACK = {"t": 0.0, "data": {}}
TRACK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "proven_accounts.json")


def track_record(handle) -> str:
    """'N of this account's M recent posts were turned into coins' (backtest/proven_accounts.py, refreshed daily)."""
    if time.time() - _TRACK["t"] > 600:
        _TRACK["t"] = time.time()
        try:
            _TRACK["data"] = json.load(open(TRACK_FILE, encoding="utf-8"))
        except Exception:
            pass
    d = _TRACK["data"]
    st = (d.get("stats") or {}).get(str(handle or "").lower())
    if not st:
        return ""
    return (f"Account track record (last 7 days): {st['copied']} of its {st['posts']} captured posts were turned into "
            f"pump.fun coins by others (average account: {d.get('base_rate', 0.13):.0%}). A strong signal the market "
            f"copies this account, not proof this post is good.\n")


def _post_block(p: dict) -> str:
    return (
        f"Author: @{p.get('handle')} ({'follower count unknown: the user pasted this link' if p.get('source') == 'manual' else str(p.get('followers', 0)) + ' followers'}) kind={p.get('kind')}\n"
        f"Has image/video: {bool(p.get('media')) or p.get('has_video')}\n"
        f"Quoted/original post author: {p.get('quoted_handle')}\n"
        + track_record(p.get("handle"))
        + f"Flagged by Uxento's own token-suggestion detector (weak signal, most image posts are): {p.get('uxento_flag', False)}\n"
        + (f"Spreading now: the word '{p['hot']['word']}' appeared in posts from {p['hot']['authors']} different "
           f"accounts in the last {p['hot']['minutes']} min (automatic counter: could be a meme taking off OR a news "
           f"story; judge which)\n" if p.get("hot") else "")
        + f"Text:\n{(p.get('text') or '')[:1200]}\n"
        f"URL: {p.get('url')}"
    )


class ApiError(Exception):
    """API/CLI/network failure (billing, limits, auth, timeout): NOT a model decision."""


# Backend: "cli" runs `claude -p` on the user's Claude plan (no API credits); "api" uses the API key.
BACKEND = os.getenv("LLM_BACKEND", "cli").lower()
CLAUDE_BIN = shutil.which("claude") or "claude"
CLI_CWD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "llm_cwd")  # neutral dir: no project context
os.makedirs(CLI_CWD, exist_ok=True)
_cli_slots = asyncio.Semaphore(2)  # keep plan usage and CPU modest


IMG_DIR = os.path.join(CLI_CWD, "img")
os.makedirs(IMG_DIR, exist_ok=True)
for _f in os.listdir(IMG_DIR):   # leftovers from a crash or restart
    try:
        os.remove(os.path.join(IMG_DIR, _f))
    except OSError:
        pass
SCORE_IMAGES = os.getenv("SCORE_IMAGES", "true").lower() != "false"
_IMG_OK = re.compile(r"^https://pbs\.twimg\.com/(media|card_img|ext_tw_video_thumb|amplify_video_thumb|tweet_video_thumb)/")
_VID_OK = re.compile(r"^https://video\.twimg\.com/")
FFMPEG = shutil.which("ffmpeg") or os.getenv("FFMPEG_PATH", "")


def _media_urls(p: dict) -> list[str]:
    import urllib.parse
    out = []
    for u in p.get("media") or []:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(str(u)).query).get("url")
        out.append(q[0] if q else str(u))
    return out


def _image_url(p: dict) -> str | None:
    """First still image of the post (photos, link cards, video thumbnails), unwrapped from Uxento's proxy link."""
    return next((u for u in _media_urls(p) if _IMG_OK.match(u)), None)


def _video_url(p: dict) -> str | None:
    return next((u for u in _media_urls(p) if _VID_OK.match(u)), None)


async def _video_frame(url: str, out_path: str) -> bool:
    """One frame ~1.5 s into the video (skips black intros), via ffmpeg reading the stream directly."""
    if not FFMPEG:
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            FFMPEG, "-nostdin", "-loglevel", "error", "-ss", "1.5", "-i", url, "-frames:v", "1", "-q:v", "3",
            "-y", out_path, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proc.wait(), timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return False
    return os.path.exists(out_path) and os.path.getsize(out_path) > 1000


async def fetch_image(p: dict) -> str | None:
    """Download the post's first image into llm_cwd/img (the only folder the scorer may read). Returns the file name
    relative to llm_cwd, or None (no image, video only, too big, or download failed). Caller deletes it."""
    if not SCORE_IMAGES:
        return None
    url = _image_url(p)
    if not url:
        vid = _video_url(p)
        if not vid:
            return None
        name = f"img/{p.get('_cid') or abs(hash(vid))}.jpg"
        return name if await _video_frame(vid, os.path.join(CLI_CWD, name)) else None
    import aiohttp
    name = f"img/{p.get('_cid') or abs(hash(url))}.jpg"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=8), headers={"User-Agent": "Mozilla/5.0"}) as r:
                if r.status != 200 or int(r.headers.get("Content-Length") or 0) > 5_000_000:
                    return None
                data = await r.read()
        if not data or len(data) > 5_000_000 or not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
            return None
        open(os.path.join(CLI_CWD, name), "wb").write(data)
        return name
    except Exception:
        return None


def drop_image(name: str | None):
    if name:
        try:
            os.remove(os.path.join(CLI_CWD, name))
        except OSError:
            pass


async def _ask_cli(model: str, system: str, user: str, image: str | None = None) -> str:
    if image:   # the model may open ONLY files under llm_cwd/img (checked: reads elsewhere are denied)
        user = (f"The post's image is saved at {image}. Open it with the Read tool first, then answer "
                f"in the required JSON.\n\n" + user)
        tools = ["--tools", "Read", "--allowedTools", "Read(./img/**)"]
    else:
        tools = ["--tools", ""]
    args = [
        CLAUDE_BIN, "-p", user, "--model", model, "--system-prompt", system,
        *tools, "--no-session-persistence", "--setting-sources", "user",
        "--strict-mcp-config", "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections",
        "--output-format", "json",
    ]
    async with _cli_slots:
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=CLI_CWD, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=90)
        except asyncio.TimeoutError:
            proc.kill()
            raise ApiError("claude cli timeout")
    try:
        j = json.loads(out.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        raise ApiError("claude cli bad output: " + err.decode("utf-8", "replace")[:160])
    db.log_llm(model, j)
    if j.get("is_error"):
        raise ApiError(str(j.get("result", "cli error"))[:200])
    return j.get("result", "")


async def _ask_api(model: str, system: str, user: str, max_tokens: int) -> str:
    r = await client.messages.create(
        model=model, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": user}],
    )
    return "".join(b.text for b in r.content if b.type == "text")


async def _ask(model: str, system: str, user: str, max_tokens: int, image: str | None = None) -> dict | None:
    last = None
    for attempt in range(2):  # retry once
        try:
            text = await (_ask_cli(model, system, user, image) if BACKEND == "cli"
                          else _ask_api(model, system, user, max_tokens))
            return _parse(text)
        except Exception as e:
            last = e
            log.warning("%s call failed (try %d): %s: %s", model, attempt + 1, type(e).__name__, str(e)[:160])
    raise ApiError(str(last))


async def triage(p: dict) -> dict | None:
    out = await _ask(HAIKU, TRIAGE_SYSTEM, _post_block(p), 120)
    if not out or "keep" not in out:
        return None  # unparseable model output
    return {"keep": bool(out["keep"]), "reason": str(out.get("reason", ""))[:200]}


TRIAGE_BATCH_SYSTEM = TRIAGE_SYSTEM.replace(
    'Answer ONLY with JSON:\n{"keep": true|false, "reason": "<max 15 words>"}',
    'You get several numbered posts. Answer ONLY with a JSON array, one object per post, in order:\n'
    '[{"i": <post number>, "keep": true|false, "reason": "<max 15 words>"}, ...]')
_ARR = re.compile(r"\[.*\]", re.S)


async def triage_batch(posts: list[dict]) -> list[dict | None]:
    """One Haiku call for several posts (the queue was ~45 deep: one call per post couldn't keep up).
    Returns one result per post, None where the model's answer is missing or unparseable."""
    if len(posts) == 1:
        return [await triage(posts[0])]
    user = "\n\n".join(f"=== POST {i + 1} ===\n{_post_block(p)}" for i, p in enumerate(posts))
    last = None
    for attempt in range(2):  # retry once
        try:
            text = await (_ask_cli(HAIKU, TRIAGE_BATCH_SYSTEM, user) if BACKEND == "cli"
                          else _ask_api(HAIKU, TRIAGE_BATCH_SYSTEM, user, 60 * len(posts)))
            break
        except Exception as e:
            last = e
            log.warning("batch triage failed (try %d): %s: %s", attempt + 1, type(e).__name__, str(e)[:160])
    else:
        raise ApiError(str(last))
    out: list[dict | None] = [None] * len(posts)
    m = _ARR.search(text or "")
    try:
        arr = json.loads(m.group(0)) if m else []
    except json.JSONDecodeError:
        arr = []
    for k, o in enumerate(arr if isinstance(arr, list) else []):
        if not isinstance(o, dict) or "keep" not in o:
            continue
        try:
            i = int(o.get("i", k + 1)) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(posts):
            out[i] = {"keep": bool(o["keep"]), "reason": str(o.get("reason", ""))[:200]}
    return out


TRIAGE_SCORE_BATCH_SYSTEM = """You quickly rate social posts as pump.fun meme-coin narratives. You get several numbered
posts. Answer ONLY with a JSON array, one object per post, in order:
[{"i": <post number>, "score": 0-100, "reason": "<max 12 words>"}, ...]
High: one clear mascot, catchphrase or visual; funny or absurd; crypto Twitter would repost it; an obvious short ticker.
Low: generic news, price talk, listings, politics/partisan drama, tragedies or deaths, real minors, scams, plain
announcements, replies that make no sense alone. Most posts deserve < 30; use the full range so posts can be ranked."""


async def triage_score_batch(posts: list[dict]) -> list[dict | None]:
    """Item-7 variant of triage: a rough 0-100 score per post in one Haiku call (rank instead of keep/drop)."""
    user = "\n\n".join(f"=== POST {i + 1} ===\n{_post_block(p)}" for i, p in enumerate(posts))
    last = None
    for attempt in range(2):
        try:
            text = await (_ask_cli(HAIKU, TRIAGE_SCORE_BATCH_SYSTEM, user) if BACKEND == "cli"
                          else _ask_api(HAIKU, TRIAGE_SCORE_BATCH_SYSTEM, user, 50 * len(posts)))
            break
        except Exception as e:
            last = e
            log.warning("score triage failed (try %d): %s: %s", attempt + 1, type(e).__name__, str(e)[:160])
    else:
        raise ApiError(str(last))
    out: list[dict | None] = [None] * len(posts)
    m = _ARR.search(text or "")
    try:
        arr = json.loads(m.group(0)) if m else []
    except json.JSONDecodeError:
        arr = []
    for k, o in enumerate(arr if isinstance(arr, list) else []):
        if not isinstance(o, dict) or "score" not in o:
            continue
        try:
            i, sc = int(o.get("i", k + 1)) - 1, int(o["score"])
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(posts):
            out[i] = {"score": sc, "keep": sc >= TRIAGE_KEEP_SCORE, "reason": str(o.get("reason", ""))[:200]}
    return out


TRIAGE_KEEP_SCORE = int(os.getenv("TRIAGE_KEEP_SCORE", "20"))


async def score(p: dict, model: str = SONNET, image: str | None = None) -> dict | None:
    """Full rubric score. model=HAIKU is the cheap gate in front of Sonnet (see main._score_stage).
    image: file from fetch_image(); the model looks at it (CLI backend only)."""
    out = await _ask(model, SCORE_SYSTEM, _post_block(p), 700, image)  # may raise ApiError
    if not out or "score" not in out:
        return None
    try:
        out["score"] = int(out["score"])
    except (TypeError, ValueError):
        return None
    out["ticker"] = str(out.get("ticker", "")).upper().lstrip("$")[:6]
    out["name"] = clean_name(out.get("name"), out["ticker"])
    out["theme"] = re.sub(r"[^a-z0-9-]+", "", re.sub(r"[\s_]+", "-", str(out.get("theme") or "").strip().lower())).strip("-")[:40]
    out["category"] = str(out.get("category") or "").strip().lower() if str(out.get("category") or "").strip().lower() in CATEGORIES else "other"
    if not image or out.get("image_use") not in ("post", "generate"):
        out["image_use"] = "generate"          # the model never saw an image: it can't vouch for one
    return out
