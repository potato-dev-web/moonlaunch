"""Wikipedia 'most read yesterday' (public pageviews API, one small request per day, no key, no user data sent).
LOG-ONLY signal (16 Dec back-test, only 2 days: coins matching a top-1000 article ran 9.8% vs 2.6%, n=133 matched, too few to trust).
match(words) -> {"rank", "title"} for the best-ranked article whose significant words ALL appear in `words`, else None."""
import datetime as dt
import json
import logging
import os
import re
import threading
import urllib.request

log = logging.getLogger("wiki")
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wiki_top.json")
SKIP = re.compile(r"^(Main_Page|Special:|Wikipedia:|Portal:|Help:|Category:|Template:|File:|Talk:|Deaths_in_|List_of_|\.)")
_s = {"day": None, "items": [], "busy": False}


def _words(t: str) -> set[str]:
    import theme
    return theme.words(t)


def _load_file():
    try:
        j = json.load(open(FILE, encoding="utf-8"))
        _s["day"], _s["items"] = j["day"], [(set(w), r, t) for w, r, t in j["items"]]
    except Exception:
        pass


def _fetch(day: dt.date):
    u = f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/{day:%Y/%m/%d}"
    req = urllib.request.Request(u, headers={"User-Agent": "moonlaunch-research/1.0"})
    arts = json.load(urllib.request.urlopen(req, timeout=20))["items"][0]["articles"]
    items = []
    for a in arts:
        if SKIP.match(a["article"]):
            continue
        t = a["article"].replace("_", " ")
        w = _words(t)
        if 1 <= len(w) <= 3:
            items.append((sorted(w), a["rank"], t))
    json.dump({"day": str(day), "items": items}, open(FILE, "w", encoding="utf-8"))
    _s["day"], _s["items"] = str(day), [(set(w), r, t) for w, r, t in items]


def refresh_async():
    """Yesterday's list, at most once a day, in a background thread (never blocks the pipeline; failures are ignored)."""
    yday = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)
    if _s["busy"] or _s["day"] == str(yday):
        return
    if _s["day"] is None:
        _load_file()
        if _s["day"] == str(yday):
            return
    _s["busy"] = True

    def run():
        try:
            _fetch(yday)
            log.info("wiki: loaded %d articles for %s", len(_s["items"]), yday)
        except Exception as e:
            log.warning("wiki fetch failed: %s", str(e)[:100])
        finally:
            _s["busy"] = False
    threading.Thread(target=run, daemon=True).start()


def match(words: set) -> dict | None:
    best = None
    for ws, rank, title in _s["items"]:
        if ws and ws <= words and (best is None or rank < best["rank"]):
            best = {"rank": rank, "title": title}
    return best
