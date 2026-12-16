# Task: find FREE improvements to the Meme Launcher pipeline

You are working in the repo at the current directory (Python 3.12 asyncio, single process, SQLite `meme.db`). Read the code first: `main.py`, `filter.py`, `score.py`, `race.py`, `vamp.py`, `gate.py`, `ingest_chain.py`, `launch.py`, `exit.py`, `art.py`, `sol.py`, `tg_bot.py`, `db.py`, `config.py`, `server.py`, and `extension/` (Chrome MV3 capture of the Uxento feed). Then query `meme.db` for real data (funnel by `candidates.decision`, scores, `shadow_eval`, `coin_stats`, `coins`, `suggestions`).

## Goals (in priority order)
1. **Make as much money as possible.**
2. **As fast as possible.** Timing is everything: the system must jump on narratives that get popular almost instantly, not an hour later. Every second of latency from "post appears" to "coin is live" costs money.
3. **Ultimately with almost no money put in.** Launch capital is tiny (the wallet holds ~0.017 SOL, about $1). Dev buys are ~0.002 SOL. Everything must work on free tiers and the user's existing Claude plan usage (`claude -p`). No new paid services, no API credits, no paid data feeds.

## What the system does
Uxento tweet feed (DOM-captured by the extension) and on-chain "vamp" coins (pump.fun coins that pumped and got abandoned) -> cheap rule filter -> Haiku triage -> Sonnet score -> race check against pump.fun coins already launched on the same narrative (free PumpApi stream) -> gate (MIN_SCORE, daily caps, kill switch, Telegram approval) -> launch (PumpPortal local tx, signed locally, one wallet) -> exit rules (sell 50% at 2x, rest at 4x, or all after 60 min if volume is low) -> hourly creator-fee claims. Modes: shadow / approve / auto. `DRY_RUN=true` by default.

## What we know so far (shadow mode, ~1 hour of data)
- 212 posts captured; only 8 reached Sonnet; best score was 33 against `MIN_SCORE=75`. Nothing would have launched. The feed is mostly news, not memes.
- Tweet cards expose no views/likes, only follower count and "Xs ago". Uxento's plaintext `token-suggestion-event` socket event is captured as a weak signal (~10% of posts matched). Its tweet frames are encrypted and we deliberately do NOT decrypt or reverse-engineer them.
- Latency: LLM calls take 6-9 s each (Haiku then Sonnet, sequential), so capture-to-score is roughly 15-20 s. The score JSON now stores `latency_s`.
- The "one copy with real volume already exists" race rule is NOT implemented. Vamp thresholds are guesses. The filter's "new phrase" rule is too loose. Quote-card text includes the quoted author's header line.
- Some pump.fun coins show wash-trading (big volume from 1-7 buyers), so volume alone is not trustworthy.
- Economics are unproven: a 0.002 SOL dev buy earns almost nothing unless the coin gets real volume. Creator fees depend on volume.

## Treat my summary with suspicion
The numbers above come from about 47 minutes of data and were written by another model. Verify them against `meme.db` and the code before relying on them. In particular: `shadow_eval` was empty until now (it only recorded scores of 70+; it now records 30+, so early rows are sparse), the PumpApi stream costs about 60 GB/day of bandwidth (unconfirmed whether the user's connection allows that; `PUMPAPI_LIVE=false` turns it off), and pump.fun's creation cost on top of the dev buy is unmeasured. If the data is too thin to support a conclusion, say so and describe exactly what to collect and for how long, rather than guessing.

## Challenge the premise
Do not assume "launch copies of viral posts" is profitable. Test it. Questions to answer with data or a back-test: What fraction of coins launched on a trending narrative reach any real volume, and how fast? Is being first worth more than being right? Does a launch even cover its own cost (rent plus fees plus a 0.002 SOL dev buy) through creator fees? Are there free, low-risk variants (for example launching only on very high-confidence posts, only on vamp relaunches, or only within N minutes of the post) that change the math? If the honest answer is that no free variant is profitable at this capital, say that clearly and say what minimum capital or edge would be needed.

## Your job
Find improvements that are **free** (no new spend, no new paid APIs, no extra credentials) and rank them by expected money gained per unit of effort. Look at:
1. **Speed:** where does time go between "post appears" and "coin live"? Parallelize or merge Haiku+Sonnet, pre-generate art/metadata, pre-warm the IPFS upload and PumpPortal tx build, cache blockhash, skip stages for obviously strong or obviously dead posts, early-exit rules, anything that cuts seconds. Measure from `latency_s` and the code, don't guess.
2. **Signal quality:** better free signals of "about to go viral" (post velocity across the feed, repeated phrase/mascot across multiple accounts, Uxento flag selectivity, follower-weighted velocity, quote/repost cascades, cross-checking with what is already trending on pump.fun via the free stream). Check whether the score actually predicts anything using `shadow_eval` data.
3. **Race and copy timing:** how early do copies of a narrative appear on pump.fun relative to the post, and which ones run? Use `coins`, `coin_stats` and the free PumpApi replay (`https://replay.pumpapi.io/YYYY/MM/DD/HH.jsonl.zst`, free historical data) to back-test the whole strategy offline against past days, so we learn what would have made money without spending anything.
4. **Economics:** realistic cost per launch (rent plus fees), expected creator-fee income vs cost, best dev-buy size, whether the exit rules fit how these coins actually behave, whether the vamp lane is worth keeping. Say plainly if the strategy cannot be profitable at this capital, and what would change that.
5. **Filter/prompt fixes:** loosen what wrongly drops good posts, tighten what wastes LLM calls, reduce Claude-plan usage per candidate.
6. **Reliability and safety:** anything that could lose money or silently stop (reconnects, stuck workers, duplicate launches, double claims).

## Hard rules (do not break)
- **Never print, log, commit or paste `.env` contents or any key/JWT/private key.** Check variables for presence only.
- **Do not spend SOL, send any transaction, or flip `DRY_RUN=false`, `MODE=approve` or `MODE=auto`.** Any step that spends SOL needs the user's explicit go-ahead in chat first. Read-only RPC calls (balance, simulate) are fine; keep Helius calls minimal (free plan; no websockets, no `getProgramAccounts`, no price polling).
- Launch rules stay: one wallet, no bundling, no wash trading, no fake socials, no copyrighted images or real people's photos, descriptions that link the source and never claim the author endorses the coin.
- Do not decrypt or reverse-engineer Uxento's encrypted frames. Do not use PumpApi's Lightning trading (it needs a private key). Do not add paid APIs or paid tiers.
- Smallest working version first, no extra abstractions. Every network call: timeout, retry once, log. Read current docs before writing code against any third-party API.
- The live pipeline may be running (`main.py`, shadow mode) against `meme.db`. Don't corrupt it: test against a copy (`DB_PATH` env var) and delete test databases afterwards.

## Environment notes
- Windows 11. Use the venv: `.venv\Scripts\python`. PowerShell is the primary shell (Git Bash also works). Set `PYTHONIOENCODING=utf-8` to avoid cp1250 print errors. Pipe multi-line Python into `python -` rather than inline quoting. Do not use `python -I` (it breaks project imports).
- `claude -p` calls run from the neutral `llm_cwd/` folder with trimming flags (about $0.0013 equivalent each, 6-9 s). Keep daily LLM volume reasonable (`MAX_LLM_CALLS_PER_DAY`); the user's Claude plan limit is the real budget.
- The live process runs as a background task with `MODE=shadow`. Do not stop or restart it without telling the user. If you change code it imports, say that a restart is needed.
- Telegram is connected and working (only the configured chat can control the bot).

## Open decisions to hand back to the user (do not decide silently)
`MIN_SCORE`, `DAILY_SOL_BUDGET` (placeholder 0.05 SOL, wallet holds less), `DEV_BUY_SOL`, race limits, and whether and when to do the first real test launch (it spends SOL and is public and irreversible).

## Deliverable
1. A ranked list of improvements: what, why (with numbers from our data where possible), estimated effort, expected impact on money and on speed, and risk. Mark each "free" and say what it relies on.
2. For the top 3-5, implement them (shadow/dry-run only), test them, and report what changed and how you verified it.
3. Keep the report plain and short: findings first with evidence, then what you changed, then what is still unknown. No hype, and no claim of "profitable" without numbers behind it.
4. A short, honest verdict: with this capital and these free sources, what is the realistic upside, and what is the single biggest unknown to measure next?
