"""'Same joke everywhere' detector. No LLM, no network: counts distinctive words across posts.

A word is HOT when, inside the last WINDOW_S seconds, it appears in posts from >= MIN_AUTHORS different accounts
AND it was (almost) unseen in the 24h before that window. New + spreading = going viral right now.
News words that are always around ("Trump", "Breaking") are never new, so they don't fire."""
import re
import time
from collections import defaultdict

import db

WINDOW_S = 600
MIN_AUTHORS = 3
MAX_PRIOR = 1          # times the word may have appeared in the 24h before the window and still count as new
IGNORE_AUTHORS = {"bot"}
STOP = {
    "breaking", "just", "news", "update", "today", "video", "watch", "live", "official", "new", "this", "that",
    "with", "from", "they", "them", "their", "what", "when", "will", "have", "been", "more", "says", "said",
    "after", "about", "your", "here", "there", "dont", "it's", "thanks", "thank", "open", "scan", "deploy",
    "translate", "view", "hide", "deleted", "instagram", "crop", "replying", "retweeted", "show", "read",
}

_seen: dict[str, list[tuple[float, str]]] = defaultdict(list)   # word -> [(ts, author)]
_loaded = {"done": False}


def tokens(text: str) -> set[str]:
    """Hashtags, $tickers, ALLCAPS or Capitalized words >= 4 chars (same idea as filter.py), lowercased.
    Lines that look like a quoted-tweet header (@handle, '· 12K ·', '12s ago') are skipped."""
    out = set()
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("@") or "·" in s or re.fullmatch(r"-?\d+[smhd] ago|now|[\d.]+[KMB]?", s, re.I):
            continue
        letters = [ch for ch in s if ch.isalpha()]
        shouting = letters and sum(ch.isupper() for ch in letters) / len(letters) > 0.6   # ALL-CAPS headline
        for m in re.finditer(r"[#$]?[A-Za-z][A-Za-z0-9']{3,}", s):
            w = m.group(0)
            before = s[:m.start()].rstrip()
            sentence_start = not before or before[-1] in ".!?:\"'“(-–—🚨"
            if w[0] in "#$":
                pass                                   # hashtags / $tickers always count
            elif shouting or sentence_start or not w[0].isupper():
                continue                               # headline caps, first word of a sentence, plain words
            k = w.lower().lstrip("#$")
            if len(k) >= 4 and k not in STOP and not k.endswith("'s"):
                out.add(k)
    return out


def _load():
    """Warm the counts from the last 24h of stored posts, so a restart doesn't make every word look new."""
    rows = db.conn().execute("SELECT text, author, ts FROM candidates WHERE source='uxento' AND ts > ?",
                             (time.time() - 86400,)).fetchall()
    for r in rows:
        add(r["text"], r["author"], r["ts"])
    _loaded["done"] = True


def add(text: str, author: str, ts: float | None = None):
    author = (author or "").lower()
    if author in IGNORE_AUTHORS:
        return
    ts = ts or time.time()
    for w in tokens(text):
        _seen[w].append((ts, author))


def _prune(now: float):
    cutoff = now - 86400
    for w in [w for w, v in _seen.items() if v and v[-1][0] < cutoff]:
        del _seen[w]


def hot(text: str, now: float | None = None) -> dict | None:
    """The hottest new-and-spreading word in this post, or None: {'word', 'authors', 'minutes'}."""
    now = now or time.time()
    best = None
    for w in tokens(text):
        hits = _seen.get(w, [])
        recent = {a for t, a in hits if now - WINDOW_S <= t <= now}
        prior = sum(1 for t, _ in hits if now - 86400 <= t < now - WINDOW_S)
        if len(recent) >= MIN_AUTHORS and prior <= MAX_PRIOR:
            first = min(t for t, _ in hits if t >= now - WINDOW_S)
            if not best or len(recent) > best["authors"]:
                best = {"word": w, "authors": len(recent), "minutes": round((now - first) / 60, 1)}
    return best


def observe(p: dict) -> dict | None:
    """Call once per captured post: records it and returns the hot word it carries (if any)."""
    if not _loaded["done"]:
        _load()          # loads this post too (it is already in the DB), so don't add it twice
    else:
        add(p.get("text"), p.get("handle") or p.get("author"))
        if len(_seen) > 50_000:
            _prune(time.time())
    return hot(p.get("text"))
