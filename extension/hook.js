// Runs in the PAGE (MAIN world) at document_start: wraps WebSocket and relays
// every incoming frame to content.js via window.postMessage.
(() => {
  const NativeWS = window.WebSocket;
  if (!NativeWS || NativeWS.__memeHooked) return;

  function relay(url, data) {
    try {
      if (typeof data !== "string") return; // text frames only
      // Only Uxento's plaintext suggestion events are of interest (tweet frames are encrypted).
      if (!data.startsWith('42["token-suggestion-event"')) return;
      window.postMessage({ __meme: "ws", url: String(url), data: data.slice(0, 200000) }, "*");
    } catch (_) {}
  }

  function HookedWS(url, protocols) {
    const ws = protocols === undefined ? new NativeWS(url) : new NativeWS(url, protocols);
    ws.addEventListener("message", (ev) => relay(url, ev.data));
    return ws;
  }
  HookedWS.prototype = NativeWS.prototype;
  for (const k of ["CONNECTING", "OPEN", "CLOSING", "CLOSED"]) HookedWS[k] = NativeWS[k];
  HookedWS.__memeHooked = true;
  window.WebSocket = HookedWS;
})();
