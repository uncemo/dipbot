"""
All the knobs in one place. Change these, not the logic.

Percentages are plain numbers: 5.0 means 5%.
Per-name step sizes live in watchlist.py, not here.
"""

# ---- money ----
BUDGET_FRACTION_OF_EQUITY = 0.05   # max money in one name = this fraction of account equity
                                   # ($100k paper account -> $5,000 per name, fully scaled in)
MAX_OPEN_POSITIONS = 6             # never hold more than this many names at once

# ---- scaling in ----
# Slice of the per-name budget bought at each ladder level (1 step, 2 steps, ...).
# Later slices are bigger: the deeper the drop, the better the price.
# Must sum to 1.0. Length = number of ladder levels.
TRANCHE_FRACTIONS = [0.15, 0.25, 0.30, 0.30]

# ---- exits ----
# Take profit is measured from the AVERAGE entry price and scales with how far
# that average sits below yesterday's close: a 3% average discount targets +0.9%.
TAKE_PROFIT_FRACTION = 0.30
MIN_TAKE_PROFIT_PCT = 0.6          # floor so tiny targets are not eaten by the spread
# Stop loss: the stock has fallen one full step beyond the LAST ladder level.
# With 4 levels, that is 5 steps on the day (AAPL: -7.5%, CRWV: -20%).
STOP_STEPS_BEYOND_LADDER = 1.0

# ---- short side ----
# Mirror image: a stock spikes on no news, short in slices on the way up,
# cover on the pullback. Works on Alpaca paper; a real account needs margin.
SHORTS_ENABLED = True

# ---- timing ----
CHECK_EVERY_SECONDS = 15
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
