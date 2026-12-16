"""Solana helpers: local wallet, Helius RPC (credit-conscious), PumpPortal local-transaction builder.
Helius free plan: 10 RPS, 1 sendTransaction/s, 1M credits/month. Used ONLY for sending, confirming,
simulating and balance checks. The RPC URL contains the API key: it is never logged.
The private key never leaves this process: PumpPortal only returns an UNSIGNED transaction; we sign here."""
import asyncio
import base64
import logging
import time

import aiohttp
from solders.keypair import Keypair
from solders.transaction import VersionedTransaction

import config
import db
import tg_bot

log = logging.getLogger("sol")
LOCAL_API = "https://pumpportal.fun/api/trade-local"
RPC_ALERT_PER_DAY = 20_000

_last_send = 0.0
_bal = {"t": 0.0, "v": 0.0}
_alerted = {"day": ""}


def wallet() -> Keypair | None:
    try:
        return Keypair.from_base58_string(config.WALLET_PRIVATE_KEY) if config.WALLET_PRIVATE_KEY else None
    except Exception:
        return None


async def _post(session, url, **kw):
    for attempt in range(2):  # timeout + retry once
        try:
            async with session.post(url, timeout=aiohttp.ClientTimeout(total=20), **kw) as r:
                body = await r.read()
                return r.status, body
        except Exception as e:
            log.warning("POST failed (try %d): %s", attempt + 1, type(e).__name__)
            await asyncio.sleep(1)
    raise RuntimeError("network failure")


async def rpc(method: str, params: list):
    if not config.HELIUS_RPC_URL:
        raise RuntimeError("HELIUS_RPC_URL not set")
    n = db.count_rpc(1)
    day = time.strftime("%Y-%m-%d")
    if n > RPC_ALERT_PER_DAY and _alerted["day"] != day:
        _alerted["day"] = day
        await tg_bot.alert(f"Helius RPC calls today: {n} (> {RPC_ALERT_PER_DAY}). Free plan is 1M credits/month.")
    async with aiohttp.ClientSession() as s:
        status, body = await _post(s, config.HELIUS_RPC_URL,
                                   json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    import json
    j = json.loads(body)
    if "error" in j:
        raise RuntimeError(f"rpc {method}: {str(j['error'])[:200]}")
    return j["result"]


async def balance_sol(force: bool = False) -> float:
    """At most one balance call per minute unless forced."""
    if not force and time.time() - _bal["t"] < 60:
        return _bal["v"]
    kp = wallet()
    if kp is None:
        return 0.0
    r = await rpc("getBalance", [str(kp.pubkey()), {"commitment": "confirmed"}])
    _bal.update(t=time.time(), v=r["value"] / 1e9)
    return _bal["v"]


async def build_tx(body: dict) -> bytes:
    """Ask PumpPortal for an unsigned transaction (no key involved)."""
    async with aiohttp.ClientSession() as s:
        status, content = await _post(s, LOCAL_API, data=body)
    if status != 200:
        raise RuntimeError(f"pumpportal {status}: {content[:200]!r}")
    return content


def sign(raw: bytes, *keypairs: Keypair) -> VersionedTransaction:
    msg = VersionedTransaction.from_bytes(raw).message
    return VersionedTransaction(msg, list(keypairs))


async def simulate(tx: VersionedTransaction) -> dict:
    enc = base64.b64encode(bytes(tx)).decode()
    return await rpc("simulateTransaction", [enc, {"encoding": "base64", "sigVerify": False,
                                                    "replaceRecentBlockhash": True, "commitment": "processed"}])


async def _status(sig: str, history: bool):
    r = await rpc("getSignatureStatuses", [[sig], {"searchTransactionHistory": history}])
    return (r.get("value") or [None])[0]


def _state_of(st) -> str | None:
    if not st:
        return None
    if st.get("err"):
        return "failed"
    return "ok" if st.get("confirmationStatus") in ("confirmed", "finalized") else None


async def send(tx: VersionedTransaction) -> str:
    """sendTransaction, respecting the 1/s free-plan limit. The signature is known locally before sending: if the
    reply is lost (or the retry answers 'already processed') the network is asked about it before giving up."""
    global _last_send
    wait = 1.1 - (time.time() - _last_send)
    if wait > 0:
        await asyncio.sleep(wait)
    _last_send = time.time()
    sig_local = str(tx.signatures[0])
    enc = base64.b64encode(bytes(tx)).decode()
    try:
        return await rpc("sendTransaction", [enc, {"encoding": "base64", "skipPreflight": False, "maxRetries": 3}])
    except Exception:
        try:
            if await _status(sig_local, True) is not None:
                log.warning("send reported an error but the transaction is on the network: continuing")
                return sig_local
        except Exception:
            pass
        raise


async def _rebroadcast(tx) -> None:
    """Send the SAME signed transaction again (same signature, so it can land only once). The node's own retry
    (maxRetries) gives up after a few tries and a busy leader can drop the first packet: that is how a launch
    can be accepted by the RPC and still never land."""
    global _last_send
    wait = 1.1 - (time.time() - _last_send)
    if wait > 0:
        await asyncio.sleep(wait)
    _last_send = time.time()
    enc = base64.b64encode(bytes(tx)).decode()
    try:
        await rpc("sendTransaction", [enc, {"encoding": "base64", "skipPreflight": True, "maxRetries": 0}])
    except Exception:
        pass       # "already processed" etc.: the status poll decides


async def confirm_state(sig: str, mint: str | None = None, timeout: int = 60, rebroadcast=None) -> str:
    """'ok' | 'failed' | 'unknown'. With `rebroadcast` (the signed tx) it re-sends every ~2 s while it waits.
    On timeout it searches transaction history and (for a launch) looks for the mint account before saying
    'unknown', so a slow confirm is not mistaken for a failed one."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        await asyncio.sleep(2)
        if rebroadcast is not None:
            await _rebroadcast(rebroadcast)
        try:
            s = _state_of(await _status(sig, False))
        except Exception:
            continue
        if s:
            return s
    try:
        s = _state_of(await _status(sig, True))
        if s:
            return s
        if mint:
            r = await rpc("getAccountInfo", [mint, {"encoding": "base64", "commitment": "confirmed"}])
            if r.get("value"):
                return "ok"
    except Exception as e:
        log.warning("confirm lookup failed: %s", str(e)[:120])
    return "unknown"


async def confirm(sig: str, timeout: int = 60, tx=None) -> bool:
    return await confirm_state(sig, None, timeout, rebroadcast=tx) == "ok"
