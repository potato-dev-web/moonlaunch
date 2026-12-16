"""Ingest endpoint for the Chrome extension. Posts -> DB -> candidates queue."""
import asyncio
import json
import logging
import os
import time

from aiohttp import web

import config
import db

log = logging.getLogger("server")
RAW_PATH = "raw_ws.jsonl"
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
}


def make_app(queue: asyncio.Queue) -> web.Application:
    async def ingest(request: web.Request):
        if request.method == "OPTIONS":
            return web.Response(headers=CORS)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400, headers=CORS)
        posts = data if isinstance(data, list) else [data]
        new = 0
        for p in posts:
            if not isinstance(p, dict):
                continue
            ext_id = str(p.get("id") or p.get("url") or "")
            if not ext_id:
                continue
            cid = db.add_candidate(
                "uxento", ext_id, p, p.get("text") or "", p.get("handle") or p.get("author") or "",
                int(p.get("followers") or 0),
            )
            if cid is None:
                continue
            new += 1
            p["_cid"] = cid
            await queue.put(p)
            log.info("ingest #%s @%s: %s", cid, p.get("handle"), (p.get("text") or "")[:80].replace("\n", " "))
        return web.json_response({"ok": True, "new": new}, headers=CORS)

    async def raw(request: web.Request):
        """Debug sink for raw WS frames so we can learn Uxento's format. Capped at ~20 MB."""
        if request.method == "OPTIONS":
            return web.Response(headers=CORS)
        try:
            data = await request.json()
            if os.path.exists(RAW_PATH) and os.path.getsize(RAW_PATH) > 20_000_000:
                return web.json_response({"ok": False, "error": "raw log full"}, headers=CORS)
            data["url"] = str(data.get("url", "")).split("?")[0]  # never store query strings (tokens)
            with open(RAW_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.time(), **data}) + "\n")
        except Exception:
            return web.json_response({"ok": False}, status=400, headers=CORS)
        return web.json_response({"ok": True}, headers=CORS)

    async def suggest(request: web.Request):
        if request.method == "OPTIONS":
            return web.Response(headers=CORS)
        try:
            s = await request.json()
            db.add_suggestion(str(s["tweet_id"]), s.get("handle"), s.get("model"), s.get("type"), s.get("image_url"))
        except Exception:
            return web.json_response({"ok": False}, status=400, headers=CORS)
        return web.json_response({"ok": True}, headers=CORS)

    async def health(_):
        return web.json_response({"ok": True}, headers=CORS)

    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.router.add_route("*", "/ingest", ingest)
    app.router.add_route("*", "/raw", raw)
    app.router.add_route("*", "/suggest", suggest)
    app.router.add_get("/health", health)
    return app


async def start(queue: asyncio.Queue) -> web.AppRunner:
    runner = web.AppRunner(make_app(queue))
    await runner.setup()
    await web.TCPSite(runner, config.INGEST_HOST, config.INGEST_PORT).start()
    log.info("ingest listening on http://%s:%s/ingest", config.INGEST_HOST, config.INGEST_PORT)
    return runner


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    async def main():
        q = asyncio.Queue()
        await start(q)
        while True:
            await q.get()  # standalone mode: just drain

    asyncio.run(main())
