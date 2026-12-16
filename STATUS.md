# MOONLAUNCH status: 15 Dec 2026

## Changed 16 Dec (21:40)
- **Pipeline is LIVE via Telegram /live** since 18:25 (DRY_RUN=False, MODE=approve; `.env` still says shadow, the DB
  setting `live_run` overrides it at every start). 4 real launches (CONECA, XMASBN, BLOCKY, GRINCH) + 1 failed: volumes
  0.0-0.38 SOL, about 0.001 SOL fees claimed vs ~0.02 SOL create cost: net loss so far, as the back-test predicted.
- `preflight.py` now reports the real live state (it read only `.env` and showed "DRY_RUN true" while live).
- `main.py` logs "main.py exiting" / "stopped by an uncaught error" (takes effect at next restart). A restart with no such
  line before it = killed from outside (most of today's restarts were sessions restarting it on purpose).
- Daily back-test adds a **Proven-account posts** line. First 24 h: 1,324 posts, 24% copied, +23.5 SOL if counting any
  copy, but driven by slow/big-dev-buy copies (top 3 coins +16.4); the slice like ours (<=5 min, small dev buy):
  25 coins, 1 paid back, -0.066 SOL. No edge for us from proven accounts alone.

## Changed 16 Dec (00:20)
- **Rehearsal ended**: `.env` is `MODE=shadow`, `DRY_RUN=true` (backup before this: `backups/env_before_loose_triage.bak`).
- **Loose triage tested, not adopted** (`backtest/triage_loose_ab.py`, 400 posts): keeps 47% of posts (strict 9%) but copied
  13.8% vs 13.0% base: no lift, and ~5x the Haiku gate calls (LLM budget was already short: 721 `skip:llm-budget`/day).
  `TRIAGE_LOOSE` stays in score.py, off.
- **Priority triage (`TRIAGE_PRIORITY=true`)**: back-test on 3,141 posts: proven-account posts copied 40% vs 12% (in-sample;
  time-split earlier 24% vs 15%), quotes 23% vs 14%; media, followers, length show little. Proven/hot/quote posts now skip
  triage and go straight to the Haiku gate; the rest get strict triage. Check later: share of picks from priority posts.
- **Theme memory, LOG-ONLY (00:32)**: `theme.py` records for every post that passes the filter how many earlier coins (last 3 days)
  sharing its words ran (>=20 SOL, >=20 buyers) into table `theme_log`. Local SQL only: no LLM, no RPC; changes no decision.
  Evaluate after 3+ days: `backtest/theme_eval.py <db copy> <labels.csv>`. Generic words (agent, trump) match a lot: the
  evaluation compares by runner count/rate. Only adopt if it shows a clear lift.
- **`preflight.py`**: read-only go-live checklist (wallet, caps, keys, loss stop, GO rule). `golive.ps1`: YOU run it to switch
  to DRY_RUN=false + MODE=approve (asks YES, backs up .env); `.\golive.ps1 -Undo` reverses. Claude never runs it.

## Running now
- `main.py` in **approve-mode rehearsal** (`MODE=approve`, `MIN_SCORE=35`, `DRY_RUN=true`): posts scoring 35+ send an
  approval card to Telegram; approving only *simulates* the launch. It never sends a transaction. When the rehearsal
  is over, set `MODE=shadow` back (backup of the old `.env`: `backups/env_before_rehearsal.bak`).
- **Watchdog**: the Windows scheduled task "MOONLAUNCH watchdog" runs `watchdog.ps1` every 5 min and at logon, and starts
  `main.py` if it isn't running. Log: `watchdog.log`. **To stop the pipeline on purpose:** create a file named `STOP` in
  this folder, then end the `python ... main.py` processes. Delete `STOP` to resume.
- **Telegram**: alerts when the Uxento feed is silent > 10 min or the PumpApi stream is silent > 5 min (and when each
  recovers), when the daily LLM budget runs out, and a daily summary at 09:00.
- **Daily back-test** (task "MOONLAUNCH daily backtest", 09:05): `backtest/economics.py` sends to Telegram whether
  launching on our posts would have paid for itself over the last 24 h.

## Changed today
- **Launch message + selling from Telegram (23:42)**: every launch (dry or real) sends a message with the pump.fun page,
  DexScreener chart, Solscan tx and mint, plus **Sell 50% / Sell 100%** buttons (each asks "Yes, sell?" first).
  `/positions` lists open coins with links and the same buttons. Uses the exit rules' sell path (`exit.manual_sell`);
  exit rules (50% at 2x, rest at 4x or dead volume) still run. Tested on a DB copy (dry only).
- **Open next steps**: (1) triage drops almost everything (30 min: 3 of ~340 posts reached scoring), and the A/B showed it
  doesn't favour copied posts: loosening it is the next shadow test. (2) The user decides `MIN_SCORE`, `DEV_BUY_SOL`,
  `DAILY_SOL_BUDGET`, funding and going live; the daily report's GO / NOT YET line guides that.
  (3) Later: compare post-image vs generated-art coins once there are launches.
- **Coin pictures (23:50)**: the coin uses the post's own image (a frame grabbed with ffmpeg for video posts), fitted
  whole on a blurred fill; logos, characters and screenshots allowed (your call on copyright). Not used: images of an
  identifiable real person, a child, gore or a tragedy. Fallback: one soft colour + the mascot emoji, no text.
  The scorer also writes WHAT IT IS (plain sentence) and never adds jokes; approval cards lead with it.
  Each pick records which picture it used, so post-image vs generated can be compared later.
- **Rehearsal running**: `.env` has `MODE=approve`, `MIN_SCORE=35`, `DRY_RUN=true` (backup: `backups/env_before_rehearsal.bak`).
  `/testcard` sends a rehearsal card. Switch back to `MODE=shadow` when done.
- **Profit sweep (sweep.py), OFF until you turn it on**: once a day, SOL above 0.05 in the launch wallet
  (EreQ..G1wt) goes to your wallet (**SWEEP_TO** in `.env`); you get a Telegram message each time.
  Turn on: add `SWEEP_ENABLED=true` to `.env` and restart. While `DRY_RUN=true` it only simulates ("would sweep").
  Settings: `SWEEP_FLOOR_SOL` (kept for launches, 0.05), `SWEEP_MIN_SOL` (smallest sweep, 0.01), `SWEEP_TO`.
  Tested by simulation only (transfer to your wallet simulated OK; nothing sent).
- **Shadow-mode improvements (22:00)**:
  - *Images*: the Haiku gate and Sonnet now look at the post's first picture (photos, link cards, video thumbnails;
    ~98% of media posts). The scorer can read only `llm_cwd/img/` (tested: other files are refused). Off: `SCORE_IMAGES=false`.
  - *Account track record*: the models see "N of this account's M posts were turned into coins" (from `proven_accounts.json`).
  - *Feed suggestions*: every Monday at 09:05 Telegram gets accounts to ADD (copied via quotes, not in your feed) and to
    DROP (posted a lot, never copied). Nothing in Uxento changes unless you say so. `backtest/feed_suggest.py`.
  - *Triage as a score*: tested on 400 posts and **not adopted**. Neither today's triage nor a score version separates
    posts the market copies (best fifth 8% copied vs ~12% overall). Kept as `backtest/triage_ab.py` to re-test later.
- **Data bug fixed (22:04)**: the chain stream sometimes reports a trade in lamports instead of SOL, which inflated 340
  coins to millions of SOL of volume. That blocked picks via the race check ("runner exists"), polluted back-tests and
  would have fooled the loss stop. Now converted at ingest; stored rows repaired (backup: `backups/meme_*_before_volfix.db`).
  With clean data the average small coin loses ~0.003 SOL; fast first copies of our posts: 21, 10% paid back, +0.039 SOL total.
- **Pre-live safety (21:55)**:
  - *Loss stop*: in live modes, once 8 real launches (each 2 h+ old) are estimated to have lost more than 0.03 SOL in
    total (creator fees vs create cost + dev buy), it switches to shadow and messages you. `/mode approve` resumes and
    counts from zero. Settings: `LOSS_STOP_MIN_LAUNCHES`, `LOSS_STOP_SOL`, `LOSS_STOP_MATURE_H`. Shown in `/status`.
  - *Fast lane*: posts with a word spreading across accounts, or from a "proven" account (`proven_accounts.json`,
    rebuilt daily at 09:05 from the back-test), skip the pacing wait.
  - *Source link*: a launched coin's metadata carries the source X post as its `website` (provenance; no fake socials).
  - *Uxento tab*: if the feed is silent 10 min, the pipeline opens app.uxento.io/aio in Chrome once and tells you.
    Off: `AUTO_OPEN_UXENTO=false`.
- **Shadow threshold** (`SHADOW_MIN_SCORE=35`, shadow mode only): scores never got near 75 (best ~45), so shadow logged
  no picks at all. At 35 it records real "would launch" picks; the daily back-test grades them. Live modes still use
  `MIN_SCORE` (75), so raise or lower that yourself before going live.
- **Uxento feed**: switched off 162 news/politics/macro/PR accounts across groups (plus 124 in the global list) and the NEWS group's "News Feed"
  tracker. Posts from those accounts fell from 40% to 2% of the feed. Undo lists: `backups/uxento/`.
  Note: after changing Uxento settings, **reload the Uxento tab** (the capture tab keeps the old settings until it reloads).
- **LLM budget** (`main.py`): triage batches are paced so the 1,500 calls/day last until midnight, counting the gate and Sonnet calls each batch triggers (fixed 00:25 on 16 Dec; before, the budget would have run out around 05:00);
  posts from accounts under 50k followers skip the LLM (the gate rejects them anyway). Off switch: `TRIAGE_PACING=false`.
- **Haiku gate** (`main.py`, `HAIKU_GATE=25`): Haiku scores each triage-kept post first; only 25+ goes to Sonnet.
  A/B on 173 posts: ~61% fewer Sonnet calls, 9 of Sonnet's top 10 still reach Sonnet. Gated posts are stored as
  `skip:haiku-gate(N)` with `"model": "haiku"`. Off switch: `HAIKU_GATE=0`.
- **Data quality** (`ingest_chain.py`): coin stats survive restarts (before, each restart froze tracked coins' volume).

## What the data says so far (≈6 h, too little to be sure)
- Coins named after one of our posts do better than average, but for a launch like ours (dev buy ≤ 0.05 SOL, one
  wallet) only ~1% of all coins and ~8-11% of fast first copies earned back the ~0.0052 SOL cost in creator fees.
  Net result of copying our posts within 5 min: about break-even to slightly negative.
- The LLM score could not be validated: the best score all day was 44 (threshold 75), and the few winning copies came
  from posts triage had dropped.
- **No evidence yet that going live would make money.** Read the daily back-test for a few days before deciding.

## Does the score mean anything? (back-test, 4,379 posts)
- Somewhat: posts scored 35+ got turned into a coin by someone 21% of the time vs 10-12% for scores under 25.
- Accounts whose earlier posts got copied were copied more later (24% vs ~14%), a cheap signal not used yet.
- Triage drops a lot the market copies anyway (12.7% of its drops were copied), so the filter is not sharp yet.

## Ready to go live? (checked 15 Dec 21:50, nothing sent)
- Dry-run launch on a database copy: wallet loads, PumpPortal builds the create tx, it is signed locally and the
  on-chain **simulation passed**. The IPFS (Pinata) key is set. This was the first time the launch path ever ran.
- Wallet: 0.0169 SOL. One launch costs ~0.0072 SOL (0.0052 create + 0.002 dev buy), so about 2 launches.
- Caps in place: 5 launches/day, 0.05 SOL/day, dev buy capped at 0.05, live threshold MIN_SCORE=75.
- To go live (your call): in `.env` set `DRY_RUN=false` and `MODE=approve` (you confirm each launch on Telegram), and
  set `MIN_SCORE` to the bar you want (75 has never been reached; 35-45 is where the best posts score). Then end the
  python main.py processes; the watchdog restarts it within 5 min.

## Decisions that are yours
- Going live (`DRY_RUN=false`, `MODE=approve` then `auto`) spends SOL on public, irreversible launches.
- `MIN_SCORE`, `DAILY_SOL_BUDGET`, `DEV_BUY_SOL`, and topping up the wallet (~0.017 SOL ≈ 2 launches).
- Scoring with Haiku instead of Sonnet would cut Claude plan use sharply (Sonnet ≈ 81% of it); the score doesn't
  predict anything measurable yet, so little is lost. Not changed.
- The PumpApi stream uses ~107 GB/day; `PUMPAPI_LIVE=false` turns it off (race checks then rely on PumpPortal only).

## Changed 16 Dec (afternoon): LLM outage hardening (code written + tested, NOT yet live until main.py is restarted)
- Outage cause: scheduler-started main.py has no CLAUDE_CODE_ENTRYPOINT=claude-desktop, so `claude -p` calls fail with
  "Credit balance is too low"; app-session-started works on the plan. Entrypoint NOT hardcoded (billing spoof). See memory llm-credit-entrypoint.
- main.py: failed LLM calls now park posts as `retry:llm` (not error:api); `retry_loop` re-feeds them (newest first, only when the
  live queue is idle and the day's LLM budget is under 50%); failed calls are refunded from MAX_LLM_CALLS_PER_DAY; recovery alert
  moved to `note_llm_ok`. tg_bot.status_text has a new "LLM health 24h" line (calls ok, posts lost, waiting for retry).
- Test: `.venv\Scripts\python.exe backtest\test_llm_retry.py` (throwaway DB, no network). All pass.
- backtest/rescore_errors.py re-scored the 2,404 outage posts into a DB copy (not merged into meme.db yet): 39 picks, 38% copied, -0.21 SOL -> GO rule still NOT YET.

## 16 Dec (evening): feature checks on 229 Sonnet-scored labeled posts (outcome = log best volume of the matched coin, 90% bootstrap CI)
- Sonnet score predicts outcome: Spearman 0.29 [0.19, 0.39]. Picks (score >= 35) copied 44-46% vs 13% base rate.
- Item 10 CLOSED, no change: account history adds nothing on top of the score (change -0.007 [-0.047, +0.032]). Proven-account list stays only for the fast lane (speed) and the triage bypass.
- Item 11 CLOSED, no change: animal / seasonal / finance posts are not over- or under-scored (all CIs include 0). Prompt left as is.
- Back-test matching is now strict (quoted-tweet header lines ignored): copied 13.9% -> 12.8%. The daily GO result is noisy: its SOL sign flipped (-0.21 -> +0.18) from one coin link. Judge the GO rule on copied share and pick count until there is more data.
- Capture->score latency: fast lane median 13-22 s, normal lane 42-48 s (queue/pacing, not the model). Create cost 0.0052 SOL is ~99% protocol rent: nothing to cut.

## 16 Dec 16:05: outage re-score written into meme.db
- 2,436 outage posts (error:api / skip:llm-budget) re-scored with backtest/rescore_errors.py and written under decision prefix `rescored:` (drop-triage 1802, haiku-gate 463, below-min 135, pick 36). Backups: backups/meme_before_rescore_16dec.db (live DB before) and backups/rescore_16dec.db (the re-score table).
- `rescored:pick` is NOT in economics PICK_PREFIXES, so the GO rule counts only real-time picks (now 6 picks, 0 copied: NOT YET). The 36 re-scored picks are scorer-quality evidence only (they were scored hours late, without images or race check).

## 16 Dec (evening): triage and gate probe (items 7, 8) - unbiased rerun (first run sampled only copied posts: bug, fixed)
- Rough Haiku 0-100 score on 600 posts: AUC 0.52 for copied (90% CI 0.47-0.57) = no signal. Do NOT replace strict triage with it.
- Strict triage: kept posts copy ~20% vs dropped ~12% (modest real lift; an earlier note saying "no lift" was wrong).
- Haiku gate 25: of 120 gate-cut posts, 4.2% reach Sonnet >= 35 and none were copied. Gate is fine as is; no change.

## 16 Dec (night): theme v2 + dev-buy check (code written + tested, NOT live until main.py is restarted)
- **theme.py v2**: per scored post it computes (local, ~1 ms, no LLM/RPC) heat (coins on the theme in 30 min / 3 h), saturation
  (an earlier coin on the theme had already run), feed corroboration (distinct other accounts posting the same specific word in 60 min),
  entity-tag accounts (same scorer slug, 6 h) and a category runner-rate prior (14 days, shrunk). Stored in the score JSON key `th`;
  the approval card gets a "Theme:" line. `score.py` now also asks Sonnet/Haiku for `theme` (slug) and `category`.
- **Every action is OFF**: `THEME_VETO_STATES`, `THEME_STATE_PTS`, `THEME_CORR_PTS/MIN`, `THEME_ENTITY_PTS/MIN` (env). Defaults change nothing.
- **Why off** (`backtest/theme2_eval.py`, 6.9k posts, 62k coins, ONE day): the assumed sign was wrong. Posts on a theme that had
  already produced a runner: runner copy 5.0% vs 1.4% with none; corroboration 6+ other accounts 4.9% vs 1.2% (0 others). At coin level a
  coin created after a runner on its theme ran 7.8% vs 2.7% for a first coin; but exact clones by one-off wallets ran 34% (likely
  fresh-wallet bot deployers), so this is confounded and contradicts the 13 Dec replay (late copies worse). Do not veto/boost until
  re-run on 3+ days: `post_copies.py --db <copy> --csv labels.csv` then `theme2_eval.py <copy> labels.csv`.
- Tests: `.venv\Scripts\python.exe backtest\test_theme2.py` (27 checks pass); `test_llm_retry.py` still passes.
- **Dev buy (not changed, stays 0.002)**: runner rate by dev-buy band is flat 1.6-2.0% from 0.005 to 0.15 SOL, 4.3% at 0.15-0.5, 14.6% at 0.5-1,
  20% at 1-2, 26% at 2-5. All-in expected value (fees + dev position, capped 4x, 2% round trip) per launch: 0.02-0.06 SOL band -0.006
  [-0.009,-0.003]; 0.15-0.5 -0.027 [-0.033,-0.021]; 0.5-1 +0.032 [+0.011,+0.054]; 1-2 -0.022 [-0.053,+0.006]. Large dev buys are NOT safely
  recoverable in the data (about half of 0.5-5 SOL coins end below 97% of entry mcap, a quarter below ~0.5x). Backups of changed files: `backups/*_before_v2_16dec.py`.

## 16 Dec (night 2): the 7 no-money ideas (code tested; live after the next main.py restart; no .env change)
1. **#3 create cost (simulated on chain, nothing sent)**: no dev buy = **0.0030 SOL** per launch vs 0.0068 with a 0.002 dev buy (0.0048 beyond it: the buy
   opens a token account, ~0.002 rent). `DEV_BUY_SOL=0` now works (launch.py, gate.py budget now counts create cost, tg_bot no sell buttons, preflight).
   Wallet 0.0169 SOL = 5 launches instead of 2. NOT switched on: `DEV_BUY_SOL` stays 0.002 until the user decides.
2. **#1 clean label**: `backtest/farm.py`; `post_copies.py --exclude-farm N`, `theme2_eval.py <db> <labels> N`. 45% of runners were repeat-launch names.
   Organic base runner rate of filter-passed posts: 3.1% raw -> 2.2% (names >= 8x removed) -> 1.2% (>= 3x). Direction survives: a theme with an earlier
   runner / 6+ corroborating accounts still runs ~3x more (3.5% vs 1.1%, 3.4% vs 0.8%); crowded (>10 coins/30 min) 0% (n=238 / 153).
3. **#2 evidence**: launching on a theme where an earlier coin took >= 5 SOL in its first 5 min: runner 4.2-5.2% vs 2.7% first-on-theme vs 1.0-1.7% "earlier
   coins, none took off" (a dud theme). theme.py logs `evidence_min` and `dud`; switches THEME_EVIDENCE_PTS, THEME_DUD_VETO (off). A separate "follow lane" is NOT built.
4. **#4 names** (`backtest/name_features.py`, 8.7k organic coins): ALL-CAPS name 0.7% vs 4.3%, digit in name 0.6% vs 4.1%, 1-word name 4.4% vs 2.1%, ticker 4-6 chars
   4.4% vs 2.2%. score.py: prompt rules + `clean_name()` (Title Case, digit/symbol words dropped).
5. **#5 runner examples**: `backtest/runner_examples.py` built, NOT wired: examples were too noisy (fuzzy post-to-coin links, e.g. NOTFINE/HALT), would mislead the scorer.
6. **#6 Wikipedia** (`wiki.py`, `backtest/wiki_signal.py`): coins matching a top-1000 article from the day before ran 9.8% vs 2.6% but n=133 matched over only 2 days: LOG-ONLY (`th["wiki"]`).
7. **#7 hour of day** (`backtest/hour_of_day.py`, 1 day): hours with 800+ coins/h ran 0.5-1.1%, hours with 150-300 coins/h 4-5% -> attention looks fixed, a flood dilutes. theme.py logs `supply30`;
   switch THEME_SUPPLY_MAX (off).

## 16 Dec (night 3): alternating dev buy (A/B test), OFF by default
- Every other launch uses no dev buy, the rest the small buy (`DEV_BUY_ALT_ARM_SOL`, default = DEV_BUY_SOL = 0.002). Turn on/off at any moment from Telegram: `/devalt on`, `/devalt off`, `/devalt status`
  (stored in the settings table, read at every launch: no restart). `DEV_BUY_ALTERNATE=true` in .env only sets the starting state. The counter only advances when a launch is recorded.
- Each launch row stores its own dev_buy_sol, so the comparison after 30-40 launches is: runner / break-even rate for dev_buy_sol=0 vs 0.002. Test: `.venv\Scripts\python.exe backtest\test_devalt.py`.
- Needs a main.py restart to load (the Telegram command and launch.py changes). Backups: backups/*_before_devalt.py.

## 16 Dec (night 4): fixes from the Opus 5.5 review (not live until main.py restarts)
Reports: the review session's notes folder, `review_money_path_and_method_16dec_opus.md`. Backups: `backups/*_before_fixes16.py`. Test: `backtest/test_launch_safety.py` (ALL PASS), plus test_devalt / test_theme2 / test_llm_retry.
- **Lock + re-check:** `launch.LOCK` wraps re-check -> launch -> record (main.py). `gate.recheck()` re-runs mode, kill switch, duplicate name, daily cap, budget, race and post age after approval. The dev buy on the card (`p["_dev"]`) is the one the launch uses. Card shows the dev-buy line first (the 1000-char cut can't remove it). Balance is read fresh.
- **Pending row:** the launches row is written BEFORE sending (status `pending`, local signature). `sol.send` returns the local signature if the reply was lost; `sol.confirm_state` (ok/failed/unknown) searches history + mint account on timeout. `unknown` still counts in the caps and alerts you. `launch.reconcile_pending()` runs in the exit loop (rows older than 2 min; `unknown` after 10 min = failed). `failed` rows are excluded from caps, duplicate guard, loss stop and daily_pnl.
- **IPFS:** the upload now starts while the approval card is open (`launch.prefetch_uri`), Pinata timeout 45 -> 30 s. A rejected card leaves one image + json on public IPFS.
- **Loss stop / daily_pnl:** defaults now 6 launches / 0.06 SOL (env LOSS_STOP_MIN_LAUNCHES, LOSS_STOP_SOL). It can trip with no dev buy (23 launches) and with a dev buy (10), and ordinary bad luck at 8 no longer trips it. `daily_pnl` counts the dev buy once, adds the create cost, treats an unsold dev position as lost.
- **Sells:** per-coin sell lock; a second "Sell 50%" sells half of what is left (`positions.left_frac`) and the position stays watched; `EXIT_HARD_MAX_MIN=110` sells whatever the stats say; entry price = stored create mcap (`coins.mcap0_sol`), not the first 30 s poll.
- **Fees:** the estimate is persisted (`settings.fee_state`); a daily claim also runs while any real launch is under 7 days old.
- **Telegram:** `concurrent_updates(True)` so a slow sell can't block an Approve tap; guarded callback parsing.
- **preflight.py:** simulates the creator-fee claim (OK on a copy); `--pinata` uploads a 1x1 PNG to PUBLIC IPFS (not run yet, needs your OK).
- Not done from the review: dev-buy token-account rent recovery (unverified), loss stop using the dev position's live value.

## 16 Dec (night 5): /live and /stop in Telegram (not loaded until restart)
- `/live`: checks wallet >= 2 launches + Pinata key, shows caps, asks "Yes, GO LIVE" -> DRY_RUN=false, MODE=approve (every launch still needs your Approve tap), persisted (`live_run=1`, restored after a restart unless killed). `/stop`: shadow + DRY_RUN on + pending cards rejected, `killed=1` so a restart stays shadow. Open positions/fee claims keep running. Existing: `/kill`, `/mode`, `/status`. MIN_SCORE is NOT changed by /live (currently from .env). Test: backtest/test_live_stop.py. Backups: backups/*_before_live.py.

## 16 Dec (night 6): manual lane, paste an X link in Telegram (not loaded until restart)
- Send the bot any message containing an x.com / twitter.com status link. `manual.py` reads the post from X's public embed endpoint (free, no key), `main.process_manual` scores it with Sonnet (no triage, no Haiku gate), builds the art (post image when the scorer approves it), and sends YOU an approval card (marked MANUAL, 120 s timer). Approve -> same lock/re-check/launch path -> the usual "LAUNCHED" message with pump.fun / chart / tx links.
- Your tap is the filter: MIN_SCORE, race, follower and post-age limits do not apply. Still applied: daily cap, budget, kill switch, duplicate-name (24 h), re-check after approval. Auto mode still asks for a tap on manual posts. In shadow mode you get a message to /live first. Followers are unknown to the scorer (the embed has no count; the prompt says so). One LLM call, counted but never blocked by the daily LLM cap.
- Test: backtest/test_manual.py (ALL PASS, incl. one real read of the embed endpoint). Backups: backups/*_before_manual.py.
- Manual lane now also checks 'did anyone launch it first' (same race check + any similar coin in the last HOUR blocks it; the alert lists the copies). Include the word 'force' in the message to override. Backups: backups/*_before_manualrace.py.
- Priority fee raised 0.00005 -> 0.0002 SOL (config default; env PRIORITY_FEE_SOL overrides). Cost per launch ~+0.00015 SOL. Backup backups/config_before_fee.py.
- Pasted posts: the "did anyone launch it first" check now counts only coins that are really the SAME thing (same name/ticker, or 2+ shared distinctive words; one shared theme word like "christmas" does not). When blocked, the bot shows the copies with **Force (launch anyway) / Cancel** buttons (bare "force" message and the word "force" in a paste still work). Backups: backups/*_before_strict.py, *_before_forcebtn.py.

## 16 Dec (night 7): /pnl (alias /pno) in Telegram, NOT loaded yet (user has open positions; restart when they say)
- Wallet vs start balance (0.21348, setting pnl_start_sol) + open dev-buy tokens at stream price + unclaimed fees (stream volume x 0.3%, minus claimed) = estimated result, plus per-launch lines. Test: backtest/test_pnl.py. Backup: backups/tg_bot_before_pnl.py.
- Manual cards: when the scorer picks a mascot but the post has its own picture, the card shows it first and has 2 approve buttons (card picture / POST picture) + Reject; POST picture launches with the post frame (IPFS re-uploaded). Scorer told not to use generic media-icon emoji (film strip) for videos. NOT loaded yet (open positions). Backups: backups/*_before_altpic.py, score_before_emoji.py.
- Custom coin picture: send a photo (or image file) with the X link in its CAPTION; your picture becomes the coin image (card says 'Picture: YOUR picture'). Force word works in the caption. Restarted 19:37 with this + the post-picture button + /pnl. Backups: backups/*_before_custimg.py.
- Coin blurb: scorer now writes ONE short meme-voice line (60-110 chars); launch.description = line + 'Community coin, not affiliated with the source author.'; source link only in metadata website field. Backups: score_before_desc.py, launch_before_desc.py. Loaded at next restart.
- 16 Dec 20:30: pipeline shut down on purpose by user (Claude plan ran out of credit 20:21). STOP file created. To start again: delete STOP, then run watchdog.ps1 from the app session (live_run=1 restores live approve mode at startup; send /stop first if you want shadow).
