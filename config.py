import os
from dotenv import load_dotenv

load_dotenv()


def _f(name, default):
    return float(os.getenv(name, default))


def _i(name, default):
    return int(os.getenv(name, default))


ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
HELIUS_RPC_URL = os.getenv("HELIUS_RPC_URL", "")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
WALLET_PRIVATE_KEY = os.getenv("WALLET_PRIVATE_KEY", "")

MODE = os.getenv("MODE", "shadow")  # shadow | approve | auto
MIN_SCORE = _i("MIN_SCORE", 75)
# Shadow mode only: lower bar so shadow logs real "would-launch" picks we can grade against on-chain outcomes
# (scores so far top out ~45; live modes always use MIN_SCORE).
SHADOW_MIN_SCORE = _i("SHADOW_MIN_SCORE", 35)


def min_score() -> int:
    return SHADOW_MIN_SCORE if MODE == "shadow" else MIN_SCORE
MAX_LAUNCHES_PER_DAY = _i("MAX_LAUNCHES_PER_DAY", 5)
DAILY_SOL_BUDGET = _f("DAILY_SOL_BUDGET", 0.05)
DEV_BUY_SOL = _f("DEV_BUY_SOL", 0.002)
# Loss stop (live modes): back to shadow once >= LOSS_STOP_MIN_LAUNCHES real launches (each older than
# LOSS_STOP_MATURE_H hours) are estimated to have lost more than LOSS_STOP_SOL in total. Resume with /mode approve.
LOSS_STOP_MIN_LAUNCHES = _i("LOSS_STOP_MIN_LAUNCHES", 6)
LOSS_STOP_SOL = _f("LOSS_STOP_SOL", 0.06)
LOSS_STOP_MATURE_H = _f("LOSS_STOP_MATURE_H", 2)
# Profit sweep (sweep.py): once a day move SOL above SWEEP_FLOOR_SOL to SWEEP_TO (the user's own wallet).
# OFF until the user sets SWEEP_ENABLED=true; under DRY_RUN=true it only simulates.
SWEEP_ENABLED = os.getenv("SWEEP_ENABLED", "false").lower() == "true"
SWEEP_TO = os.getenv("SWEEP_TO", "")  # your own wallet, set in .env
SWEEP_FLOOR_SOL = _f("SWEEP_FLOOR_SOL", 0.05)
SWEEP_MIN_SOL = _f("SWEEP_MIN_SOL", 0.01)
DRY_RUN = os.getenv("DRY_RUN", "true").lower() != "false"
# Approval rules (all modes): only fresh posts from big accounts on a narrative nobody has launched yet
APPROVE_MAX_POST_AGE_S = _i("APPROVE_MAX_POST_AGE_S", 180)   # seconds since capture (tweet age itself is not captured)
APPROVE_MIN_FOLLOWERS = _i("APPROVE_MIN_FOLLOWERS", 50_000)
APPROVE_MAX_RACE = _i("APPROVE_MAX_RACE", 0)                 # copies already launched in the last 10 min

# Chain data: PumpApi free firehose (~0.7 MB/s, ~60 GB/day!). Set PUMPAPI_LIVE=false to turn it off.
PUMPAPI_LIVE = os.getenv("PUMPAPI_LIVE", "true").lower() != "false"
STATS_KEEP_MINUTES = _i("STATS_KEEP_MINUTES", 120)  # keep per-coin live stats this long after creation
# Vamp lane (thresholds are first guesses; shadow-only until calibrated)
VAMP_ENABLED = os.getenv("VAMP_ENABLED", "false").lower() == "true"  # off: relaunches after a runner did worst in the back-test
VAMP_MIN_VOL_SOL = _f("VAMP_MIN_VOL_SOL", 25)       # volume in the coin's first 15 min
VAMP_DEV_SOLD_FRAC = _f("VAMP_DEV_SOLD_FRAC", 0.5)  # dev sold more than this share of what they bought
VAMP_MIN_BUYERS = _i("VAMP_MIN_BUYERS", 20)         # distinct buyers: filters wash trading / one whale

# Launch / exit
PINATA_JWT = os.getenv("PINATA_JWT", "")            # free Pinata account: needed to upload coin image+metadata to IPFS
SAFETY_MAX_DEV_BUY_SOL = 0.05                        # hard ceiling regardless of .env (guards against a typo)
# Balance needed on top of the dev buy. Replay: create costs ~0.0052 SOL (median, incl. rent + fees);
# 0.006 also covers the sell tx. Was 0.01, which allowed only one launch from a 0.017 SOL wallet.
LAUNCH_MARGIN_SOL = _f("LAUNCH_MARGIN_SOL", 0.006)
# Simulated on chain 16 Dec (no tx sent): create with NO dev buy costs 0.0030 SOL in total, with a 0.002 dev buy 0.0068 SOL
# (0.0048 beyond the dev buy: the buy opens a token account, ~0.002 rent). DEV_BUY_SOL=0 skips the dev position entirely.
CREATE_COST_NO_DEV_SOL = _f("CREATE_COST_NO_DEV_SOL", 0.0030)
LAUNCH_MARGIN_NO_DEV_SOL = _f("LAUNCH_MARGIN_NO_DEV_SOL", 0.0035)


def create_cost(dev_buy: float | None = None) -> float:
    """Cost of one launch beyond the dev buy itself."""
    d = DEV_BUY_SOL if dev_buy is None else dev_buy
    return CREATE_COST_NO_DEV_SOL if d <= 0 else 0.0052
SHADOW_EVAL_MIN_SCORE = _i("SHADOW_EVAL_MIN_SCORE", 0)    # 0 = track every scored post (needed to test if scores predict anything)
# Break-even for one launch: ~0.0052 SOL create cost (replay median) / 0.30% creator fee = ~1.7 SOL of volume
BREAKEVEN_VOL_SOL = _f("BREAKEVEN_VOL_SOL", 1.7)
PRIORITY_FEE_SOL =_f("PRIORITY_FEE_SOL", 0.0002)
SLIPPAGE_PCT = _i("SLIPPAGE_PCT", 15)
EXIT_FIRST_X = _f("EXIT_FIRST_X", 2.0)               # sell 50% at 2x entry mcap
EXIT_SECOND_X = _f("EXIT_SECOND_X", 4.0)             # sell the rest at 4x
EXIT_MAX_HOLD_MIN = _i("EXIT_MAX_HOLD_MIN", 60)      # after this, sell all if volume is low
EXIT_LOW_VOL_SOL = _f("EXIT_LOW_VOL_SOL", 1.0)       # "low volume" = less than this SOL traded in the last 15 min

DB_PATH = os.getenv("DB_PATH", "meme.db")
INGEST_HOST = "127.0.0.1"
INGEST_PORT = 8787


# ---- Alternating dev buy (A/B test of 0 vs a small dev buy). Default OFF. Toggle at any moment from Telegram: /devalt on|off
# (stored in the settings table, read at every launch: no restart). Launches alternate: 1st = small buy, 2nd = none, 3rd = small buy ...
DEV_BUY_ALTERNATE = os.getenv("DEV_BUY_ALTERNATE", "false").lower() == "true"     # starting state; /devalt overrides it live
DEV_BUY_ALT_ARM_SOL = _f("DEV_BUY_ALT_ARM_SOL", 0.0) or (DEV_BUY_SOL if DEV_BUY_SOL > 0 else 0.002)   # the "small buy" arm


def alternate_on() -> bool:
    import db
    v = db.get_setting("devbuy_alt")
    return DEV_BUY_ALTERNATE if v is None else v == "1"


def next_dev_buy() -> float:
    """Dev buy for the NEXT launch. Alternation off -> DEV_BUY_SOL. On -> even launch count: small buy, odd: none.
    The counter advances only when a launch is recorded (launch.py), so a failed launch does not flip the arm."""
    if not alternate_on():
        return DEV_BUY_SOL
    import db
    return DEV_BUY_ALT_ARM_SOL if int(db.get_setting("devbuy_alt_n", "0")) % 2 == 0 else 0.0


def advance_alternation():
    import db
    if alternate_on():
        db.set_setting("devbuy_alt_n", int(db.get_setting("devbuy_alt_n", "0")) + 1)

EXIT_HARD_MAX_MIN = _i("EXIT_HARD_MAX_MIN", 110)       # sell everything at this age whatever the stats say (the stream forgets a coin at ~120 min)
