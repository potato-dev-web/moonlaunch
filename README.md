# MOONLAUNCH

An event-driven pipeline that watches X (Twitter) posts in real time, scores them with LLMs, and launches a pump.fun token on Solana when a post looks likely to be picked up by the market. Revenue model: pump.fun creator fees.

Built solo. Single-process Python 3.12 asyncio app backed by SQLite, with Telegram control and a back-testing suite.

> Status: research project. It runs end to end on mainnet, but the back-tests show no proven profit at small capital. Details under [Results](#results).

## Architecture

```
X feed (Chrome MV3 extension) ──► local HTTP server ──► filter ──► Haiku gate ──► Sonnet scorer
                                                                                     │
Solana chain streams (PumpPortal, PumpApi) ──► per-coin stats ──► race check ◄───────┘
                                                                       │
                                                         risk gate (caps, kill switch)
                                                                       │
                                              launch (local signing, IPFS metadata, art)
                                                                       │
                                                 exit / fee claims ──► Telegram + SQLite
```

| Stage | What it does |
|---|---|
| Capture | Chrome MV3 extension reads the feed DOM and pushes posts to a local server |
| Chain ingest | Consumes live Solana token streams (~100 GB/day) into per-coin stats |
| Filter + triage | Cheap rules first, then a strict triage layer |
| LLM scoring | Claude Haiku as a cheap gate, Claude Sonnet for score, name, ticker, theme and category (multimodal: reads the post image) |
| Race check | Detects whether someone already launched the same idea, or whether the theme already ran |
| Risk gate | Score threshold, daily launch and spend caps, post age, duplicate guard, kill switch, re-check after approval |
| Launch | Builds the create transaction, signs it locally, pins metadata to IPFS, picks art (post image, video frame via ffmpeg, or a generated mascot) |
| Exit | Staged sells, dead-volume exit, max hold time, scheduled creator-fee claims |
| Control | Telegram bot: approval cards, live/shadow/auto modes, positions, PnL, manual lane (paste a post link to score and launch it) |

## Engineering highlights

- **Crash-safe launches:** a `pending` row is written before sending, and `reconcile_pending()` resolves lost RPC replies, so you never get a double launch or an orphaned coin.
- **Layered safety:** shadow, approve and auto modes; dry-run; daily caps; an automatic loss stop that drops back to shadow; locks and re-checks around every launch and sell.
- **LLM cost control:** a cheap model gates the expensive one, a daily call budget is paced across the day, and failed calls are parked and retried rather than dropped.
- **Ops:** a Windows scheduled-task watchdog, a daily back-test report to Telegram, alerts when feeds go silent, a read-only preflight go-live checklist.
- **Tested:** safety, retry, manual-lane and PnL tests run against an isolated DB copy.

## Results

I ran a back-test before every decision and kept the findings even when they hurt:

- The LLM score predicts market interest: Spearman 0.29 (CI 0.19–0.39). Posts scoring ≥35 were copied by the market 44–46% of the time vs a 13% base rate.
- Getting copied is not the same as making money. With a small dev buy, about 1% of all coins and 8–11% of fast first copies earn back their create cost.
- Being first matters: the first copy of a ticker outperformed later copies by about 4x.
- Short, clean names beat ALL-CAPS and digit names (4.3% vs 0.7% runner rate).
- Live test: 4 mainnet launches, all net negative. The back-test had predicted this.

**Conclusion:** the signal is real but too weak to beat fixed costs at this capital. The pipeline now runs in shadow mode and keeps collecting data.

## Stack

Python 3.12 · asyncio · SQLite · WebSockets · Solana (local tx signing) · PumpPortal · IPFS (Pinata) · Claude (Haiku/Sonnet) · Telegram Bot API · Chrome MV3 extension · ffmpeg · PowerShell

## Ethics and rules

One wallet. No bundling, wash trading, sniping or fake socials. Every coin is labelled as a community coin not affiliated with the post's author, and the source post is linked in the metadata. No images of identifiable real people, children or tragedies.

## Setup

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # fill in your own keys; never commit .env
python main.py              # starts in shadow mode + DRY_RUN by default
```

Load `extension/` as an unpacked extension in Chrome. Run the tests with `python backtest/test_launch_safety.py`.

## License

MIT
