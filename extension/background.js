// Service worker: content script -> fetch to the local ingest server.
const BASE = "http://127.0.0.1:8787";

async function post(path, body) {
  for (let attempt = 0; attempt < 2; attempt++) { // timeout + retry once
    try {
      const ctl = new AbortController();
      const t = setTimeout(() => ctl.abort(), 4000);
      const r = await fetch(BASE + path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: ctl.signal,
      });
      clearTimeout(t);
      if (r.ok) return;
    } catch (_) {}
  }
  console.warn("meme-launcher: server unreachable", path);
}

chrome.runtime.onMessage.addListener((msg) => {
  if (msg.kind === "post") post("/ingest", msg.payload);
  else if (msg.kind === "suggestion") post("/suggest", msg.payload);
  else if (msg.kind === "ws") post("/raw", msg.payload);
});
