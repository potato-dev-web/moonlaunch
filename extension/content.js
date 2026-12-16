// Isolated world. Reads NEW post cards from the rendered Uxento feed (the WS tweet frames are
// encrypted client-side, so the DOM is the source) and forwards them via background.js.
//
// ALL selectors/patterns live in CONFIG. Uxento uses Tailwind classes (unstable), so we anchor on
// the virtualized list testid, <article>, link hrefs and visible label text instead.
const CONFIG = {
  list: "[data-testid=virtuoso-item-list]",
  card: "article",
  statusLink: 'a[href*="/status/"]',
  viewLabel: /^view$/i,        // link text of the main post's status link
  openLabel: /^open$/i,        // link text of the quoted/original post's status link
  profileImgHint: "profile_image", // skip avatars when collecting media
  startMarker: /^deploy$/i,    // text body starts after this line
  endMarker: /^translate$/i,   // ...and ends before this line
  followersRe: /^\d+(\.\d+)?[KMB]?$/i,
  settleMs: 400,               // wait for React to finish filling a freshly mounted card
};

const seen = new Set();

let observer = null;

function send(kind, payload) {
  // After an extension reload this orphaned script loses its context: stop quietly.
  if (!chrome.runtime?.id) { observer?.disconnect(); return; }
  try {
    chrome.runtime.sendMessage({ kind, payload }).catch(() => {});
  } catch (_) {
    observer?.disconnect();
  }
}

function parseCount(s) {
  const m = /^(\d+(?:\.\d+)?)([KMB]?)$/i.exec(s || "");
  if (!m) return 0;
  return Math.round(parseFloat(m[1]) * ({ K: 1e3, M: 1e6, B: 1e9 }[m[2].toUpperCase()] || 1));
}

function statusId(href) {
  const m = /\/([^/]+)\/status\/(\d+)/.exec(href || "");
  return m ? { handle: m[1], id: m[2] } : null;
}

// Layout-independent replacement for innerText: one "line" per block-level run of text nodes.
const UI_NOISE = /^(scan|deploy|translate|en|view|open|hide|deleted|drag to crop this frame|instagram|·|-?\d+[smhd] ago|now)$/i;

function textLines(root) {
  const lines = [];
  let cur = "", prevBlock = null;
  const flush = () => { const t = cur.replace(/\s+/g, " ").trim(); if (t) lines.push(t); cur = ""; };
  const blockOf = (n) => {
    let e = n.parentElement;
    while (e && e !== root) {
      const d = getComputedStyle(e).display;
      if (d !== "inline" && d !== "contents") return e;
      e = e.parentElement;
    }
    return root;
  };
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: (n) => (n.nodeType === 1 ? (/^(SVG|STYLE|SCRIPT)$/i.test(n.tagName) ? NodeFilter.FILTER_REJECT
                                           : n.tagName === "BR" ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP)
                                         : NodeFilter.FILTER_ACCEPT),
  });
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    if (n.nodeType === 1) { flush(); continue; } // <br>
    const b = blockOf(n);
    if (prevBlock && b !== prevBlock) flush();
    prevBlock = b;
    cur += n.nodeValue;
  }
  flush();
  return lines;
}

function parseCard(card) {
  if (/deleted tweet/i.test(card.textContent.slice(0, 200))) return null; // deleted: not a launchable narrative
  const links = [...card.querySelectorAll(CONFIG.statusLink)];
  const view = links.find((a) => CONFIG.viewLabel.test(a.innerText.trim()));
  const main = statusId(view?.href);
  if (!main) return null; // not rendered yet / not a tweet card
  const open = links.find((a) => CONFIG.openLabel.test(a.innerText.trim()));
  const quoted = statusId(open?.href);

  const lines = textLines(card);
  const start = lines.findIndex((l) => CONFIG.startMarker.test(l));
  if (start < 0) return null; // card not fully rendered yet (no DEPLOY button): skip rather than send junk
  let end = lines.findIndex((l, i) => i > start && CONFIG.endMarker.test(l));
  if (end < 0) end = lines.length;
  const header = lines.slice(0, start);
  const body = lines.slice(start + 1, end).filter((l) => !UI_NOISE.test(l)).join("\n");

  const profileHandle = (header.find((l) => l.startsWith("@")) || "").slice(1);
  const followers = parseCount(header.find((l) => CONFIG.followersRe.test(l)));
  const nameSpan = card.querySelector("span.truncate");
  const head = header.join(" ");
  const kind = /retweeted/i.test(head) ? "repost" : /replying to/i.test(head) ? "reply" : quoted ? "quote" : "post";

  return {
    id: main.id,
    url: `https://x.com/${main.handle}/status/${main.id}`,
    handle: profileHandle || main.handle,
    author: (nameSpan?.textContent || header[0] || "").trim(),
    followers,
    verified: !!nameSpan?.parentElement?.querySelector("svg"),
    kind,
    text: body,                       // main text + any quoted text (LLM triage separates them)
    quoted_url: quoted ? `https://x.com/${quoted.handle}/status/${quoted.id}` : null,
    quoted_handle: quoted?.handle || null,
    media: [...card.querySelectorAll("img,video")]
      .map((m) => m.currentSrc || m.src || m.poster || "")
      .filter((u) => u && !u.includes(CONFIG.profileImgHint)),
    has_video: !!card.querySelector("video"),
    via: "dom",
    seen_at: Date.now(),
  };
}

function handleCard(card) {
  setTimeout(() => {
    const p = parseCard(card);
    if (!p || seen.has(p.id)) return;
    seen.add(p.id);
    send("post", p);
  }, CONFIG.settleMs);
}

// Uxento's own "token-suggestion-event" (plaintext socket.io frame) relayed by hook.js:
// 42["token-suggestion-event",{tweetId,handle,model,type,imageUrl,timestamp}]
const seenSuggest = new Set();
window.addEventListener("message", (ev) => {
  if (ev.source !== window || ev.data?.__meme !== "ws") return;
  let arr;
  try { arr = JSON.parse(ev.data.data.slice(2)); } catch (_) { return; }
  if (arr?.[0] !== "token-suggestion-event" || !arr[1]?.tweetId) return;
  const s = arr[1];
  if (seenSuggest.has(s.tweetId)) return;
  seenSuggest.add(s.tweetId);
  send("suggestion", { tweet_id: String(s.tweetId), handle: s.handle, model: s.model, type: s.type, image_url: s.imageUrl, ts: s.timestamp });
});

// Existing cards at load are marked seen but NOT sent: only new posts count.
function primeExisting() {
  for (const c of document.querySelectorAll(`${CONFIG.list} ${CONFIG.card}`)) {
    const p = parseCard(c);
    if (p) seen.add(p.id);
  }
}

function cardsIn(node) {
  if (node.matches?.(CONFIG.card)) return [node];
  return node.querySelectorAll ? [...node.querySelectorAll(CONFIG.card)] : [];
}

function start() {
  primeExisting();
  observer = new MutationObserver((muts) => {
    for (const m of muts) {
      for (const n of m.addedNodes) {
        if (n.nodeType !== 1) continue;
        for (const c of cardsIn(n)) handleCard(c);
      }
    }
  });
  observer.observe(document.body, { childList: true, subtree: true });
}

// Feed mounts after the SPA boots: wait for the list, then start.
const wait = setInterval(() => {
  if (document.querySelector(CONFIG.list)) { clearInterval(wait); start(); }
}, 500);
