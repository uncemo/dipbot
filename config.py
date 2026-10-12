"""
All the knobs in one place. Change these, not the logic.

Percentages are plain numbers: 5.0 means 5%.
Per-name step sizes live in watchlist.py, not here.
"""

# ---- money ----
BUDGET_FRACTION_OF_EQUITY = 0.10   # max money in one name = this fraction of account equity x LEVERAGE
LEVERAGE = 4.0                     # 4x: $100k equity -> $40,000 per name fully scaled in. Intraday only, so no
                                   # interest, but losses are 4x too. 1.0 = cash only. Alpaca gives 4x day-trading
                                   # buying power; the bot checks buying power before every slice anyway.
MAX_OPEN_POSITIONS = 6             # never hold more than this many names at once
                                   # (6 x 40% = 240% of equity at full ladders, inside the 400% buying power)

# ---- scaling in ----
# The ladder starts LADDER_START_STEPS down (vs yesterday's close, in excess of
# QQQ) and adds a level every LADDER_LEVEL_STEPS after that. With 1.0 and 0.5
# and seven slices, AAPL (step 1.5%) buys at -1.5, -2.25, -3, ... -6%.
LADDER_START_STEPS = 1.0
LADDER_LEVEL_STEPS = 0.5

# Slice of the per-name budget bought at each level. Rising, because deeper is
# cheaper, except the last one, which is 25% smaller than the biggest: by then
# the stop is close and the move may be real. Must sum to 1.0.
TRANCHE_FRACTIONS = [0.08, 0.10, 0.13, 0.16, 0.18, 0.20, 0.15]

# ---- exits ----
# Take profit is measured from the AVERAGE entry price and scales with how far
# that average sits below yesterday's close: a 3% average discount targets +0.9%.
TAKE_PROFIT_FRACTION = 0.30
MIN_TAKE_PROFIT_PCT = 0.6          # floor so tiny targets are not eaten by the spread
# Stop loss: the stock has fallen this many steps beyond the LAST ladder level.
# Last level is at 4 steps, so the stop is at 5 (AAPL: -7.5%, CRWV: -20%).
STOP_STEPS_BEYOND_LADDER = 1.0

# ---- short side ----
# Mirror image: a stock spikes on no news, short in slices on the way up,
# cover on the pullback. Works on Alpaca paper; a real account needs margin.
SHORTS_ENABLED = True

# ---- timing ----
CHECK_EVERY_SECONDS = 15
CHECK_AFTER_ENTRY_SECONDS = 2      # right after a slice goes in, rescan this fast so the next slice follows at once
                                   # (Alpaca allows 200 requests/min; a scan is ~4, so do not go below 2)
FLATTEN_MINUTES_BEFORE_CLOSE = 10  # close everything this many minutes before 4pm ET
SKIP_FIRST_MINUTES = 5             # ignore the first minutes after the open
ONE_ROUND_PER_SYMBOL_PER_DAY = True  # once a name has been exited (tp or stop), leave it alone until tomorrow
                                     # (False: the ladder re-arms from slice 1 after an exit)

# ---- market-relative moves ----
# The ladder counts a name's move IN EXCESS of the index: a stock down 3% on a
# day QQQ is down 3% is just the market, not an overreaction. Set to None to
# use raw day moves. Take profit is on our own P&L and stays absolute; the stop
# fires on the worse of the raw and excess move.
MARKET_SYMBOL = "QQQ"

# ---- earnings blackout ----
# Leave a name alone on its report day and the day after. Dates come from
# Yahoo (yfinance) once a day; EARNINGS_MANUAL pins or adds dates by hand.
EARNINGS_BLACKOUT = True
EARNINGS_DAYS_BEFORE = 0
EARNINGS_DAYS_AFTER = 1
EARNINGS_MANUAL: dict[str, list[str]] = {
    # "TSM": ["2026-10-15"],
}

# ---- news filter ----
NEWS_LOOKBACK_HOURS = 12
USE_CLAUDE_FOR_NEWS = True         # second opinion from Claude when the keywords find nothing (needs ANTHROPIC_API_KEY)
CLAUDE_MODEL = "claude-opus-5-5"   # a few hundred tokens per call, ~20 calls a day: a few cents

# A dip WITH bad news is a real repricing, not an overreaction: skip the long.
NEGATIVE_KEYWORDS = [
    "lawsuit", "sued", "fraud", "sec investigation", "sec probe", "justice department", "doj probe",
    "antitrust", "misses", "missed estimates", "cuts guidance", "lowers guidance", "guidance cut",
    "disappoint", "downgrade", "recall", "bankrupt", "layoffs", "resigns", "steps down",
    "ceo exits", "data breach", "hacked", "hackers", "trading halted", "delisting", "dilution",
    "share offering", "stock offering", "secondary offering", "short report", "hindenburg",
    "export ban", "export restrictions", "tariff",
]
# A spike WITH good news is a real repricing too: skip the short.
POSITIVE_KEYWORDS = [
    "beats estimates", "beat estimates", "beats expectations", "tops estimates", "raises guidance",
    "upgraded", "upgrades", "price target raised", "to acquire", "acquired by", "buyout", "takeover",
    "contract win", "wins contract", "record revenue", "fda approval", "buyback",
    "added to s&p", "joins s&p", "multiyear deal", "multi-year deal",
]

assert abs(sum(TRANCHE_FRACTIONS) - 1.0) < 1e-9, "TRANCHE_FRACTIONS must sum to 1"
