"""
All the knobs in one place. Change these, not the logic.

Percentages are plain numbers: 5.0 means 5%.
Per-name step sizes live in watchlist.py, not here.
"""

# ======================= THE TWO DIALS =======================
# RISK, 1 to 6. One number that sets size and safety together:
#
#   RISK  per name   first slice  max names  worst single trade*  daily stop
#    1       5%         1%           4            0.15%              0.50%
#    2      10%         2%           6            0.30%              0.95%
#    3      20%         4%           6            0.60%              1.50%
#    4      30%         6%           8            0.90%              1.95%
#    5      40%         8%          10            1.20%              3.00%
#    6      50%        10%          20            1.50%              5.00%
#
# (all as % of account equity; *a full ladder hitting the 3% max loss)
# The daily stop closes everything open and takes no new trades for the day.
RISK = 2

# BIAS, -1 to +1. Direction. +1 longs only, -1 shorts only, 0 neutral;
# +0.5 gives shorts half the money, -0.5 gives longs half. Stacks with the
# per-name tilts in watchlist.py and the automatic S&P tape read below.
BIAS = 0.0

# The bias meter: let the bot set BIAS itself. At each of these New York
# times it reads SPY/QQQ trend, watchlist breadth and market-wide headlines,
# asks Claude for a lean between -1 and +1, and uses that as BIAS until the
# next reading (capped at +/- BIAS_METER_MAX). BIAS above is the fallback.
BIAS_METER = True
BIAS_METER_TIMES = ["07:45", "11:30", "14:30"]
BIAS_METER_MAX = 0.75
NEWS_LEAN = True                   # Claude also reads each name's own headlines on the same schedule (news_lean.py)
NEWS_LEAN_MAX = 0.5                # a name's news lean is clamped to +/- this: long budget x(1+lean), short x(1-lean)
NEWS_LEAN_LOOKBACK_HOURS = 18

_RISK_LEVELS = {       # per-name % of equity, max open names, daily stop %
    1: (5.0, 4, 0.50),
    2: (10.0, 6, 0.95),
    3: (20.0, 6, 1.50),
    4: (30.0, 8, 1.95),
    5: (40.0, 10, 3.00),
    6: (50.0, 20, 5.00),
}
assert RISK in _RISK_LEVELS, "RISK must be 1..6"
assert -1.0 <= BIAS <= 1.0, "BIAS must be between -1 and +1"
PER_NAME_PCT_OF_EQUITY, MAX_OPEN_POSITIONS, MAX_DAILY_LOSS_PCT = _RISK_LEVELS[RISK]
DAILY_LOSS_FLATTEN = True          # when the daily stop hits, close everything open at once

# ================== ADVANCED: usually leave alone ==================
# The three values above can be overridden here if you must, e.g.
# MAX_OPEN_POSITIONS = 10. The bot checks buying power before every slice, so
# a level that exceeds the account's margin just runs out of buying power
# before it runs out of names: with 2x margin (the current paper account)
# RISK 4 (8 x 30% = 240%) is the last level that fully fits; with 4x
# day-trading buying power RISK 5 (10 x 40% = 400%) just fits and RISK 6 is
# capped by buying power; a real account needs margin for anything over 100%.

# ---- risk (None = off) ----
# Per-position hard stop on the position's OWN P&L from average entry, on top
# of the ladder stop. 3.0 would have capped a full META ladder at ~$1,200.
MAX_POSITION_LOSS_PCT = 3.0
# Exposure caps, as % of equity. Gross = all longs plus all shorts. Net = longs
# minus shorts, so five shorts at once count as one big bet on a bounce.
MAX_GROSS_EXPOSURE_PCT = None      # e.g. 250
MAX_NET_EXPOSURE_PCT = None        # e.g. 100
# Time stop: a position still at or below STALE_POSITION_MAX_SLICES after
# STALE_POSITION_MINUTES is dead money (ARM/ORCL/MSFT on day one sat 5 h for
# nothing). Closed at market and counted as that name's round for the day.
STALE_POSITION_MINUTES = None      # e.g. 120
STALE_POSITION_MAX_SLICES = 1

# ---- scaling in ----
# The ladder starts LADDER_START_STEPS down (vs yesterday's close, in excess of
# QQQ) and adds a level every LADDER_LEVEL_STEPS after that. With 1.0 and 0.5
# and seven slices, AAPL (step 1.5%) buys at -1.5, -2.25, -3, ... -6%.
LADDER_START_STEPS = 1.0
LADDER_LEVEL_STEPS = 0.5

# Slice of the per-name budget bought at each level. Front-loaded: most moves
# revert after one to three levels, so that is where the money should be
# working. The deeper slices shrink; by the last one the stop is close and the
# move may be real. Must sum to 1.0.
TRANCHE_FRACTIONS = [0.20, 0.16, 0.15, 0.14, 0.13, 0.12, 0.10]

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
FLATTEN_MINUTES_BEFORE_CLOSE = 10  # close everything this many minutes before the day ends (8pm ET with
                                   # extended hours, 4pm without); retried every scan until it is flat
SKIP_FIRST_MINUTES = 5             # no NEW slices in the first minutes after a session starts (opening prints are
                                   # noise); exits, stops and take-profits still run every scan from the first bell
ONE_ROUND_PER_SYMBOL_PER_DAY = True  # once a name has been exited (tp or stop), leave it alone until tomorrow
                                     # (False: the ladder re-arms from slice 1 after an exit)

# ---- extended hours ----
# Trade pre-market (from 4:00 ET) and after-hours (to 20:00 ET) as well. Alpaca
# only takes LIMIT orders outside 9:30-16:00, so extended-hours slices and
# exits are limits priced a little through the quote; regular hours still use
# market orders. The free IEX feed only prints trades roughly 8:00-17:00 ET
# and thinly, so a name is skipped whenever its last trade or quote is stale.
EXTENDED_HOURS = True
# Alpaca takes orders 4:00-20:00 ET, but prices come from the data feed, and the
# free IEX feed only has them roughly 8:00-17:00 ET. So by default the bot's day
# is 8:00 to 17:00 (1.5 h before the open, 1 h after the close). On the paid SIP
# feed set DATA_FEED = "sip", 5.5 and 4.0 for the full 4:00-20:00.
DATA_FEED = "iex"
PRE_MARKET_HOURS_BEFORE_OPEN = 1.5
AFTER_HOURS_HOURS_AFTER_CLOSE = 1.0
EXTENDED_HOURS_LIMIT_SLIP_PCT = 0.3   # buy limit = ask x 1.003, sell limit = bid x 0.997: crosses the spread so it fills
MAX_PRICE_AGE_SECONDS = 120           # no trade or two-sided quote this recent -> no price -> name skipped this scan
MARKET_PRICE_MAX_AGE_SECONDS = 900    # the index (QQQ) trades thinly on IEX pre-market: accept a print up to 15 min old for it
MAX_SPREAD_PCT = 1.0                  # a quote wider than this means no real market: skip the name
STALE_ORDER_SECONDS = 60              # an unfilled limit order older than this is cancelled and the ladder recounted

# ---- market-relative moves ----
# The ladder counts a name's move IN EXCESS of the index: a stock down 3% on a
# day QQQ is down 3% is just the market, not an overreaction. Set to None to
# use raw day moves. Take profit is on our own P&L and stays absolute; the stop
# fires on the worse of the raw and excess move.
MARKET_SYMBOL = "QQQ"

# ---- S&P tape bias ----
# On a day the S&P is strongly up, a short is fighting the tape; strongly
# down, a long is. Trades AGAINST a strong tape get MARKET_BIAS_AGAINST of the
# budget (0 = not taken at all), trades WITH it get MARKET_BIAS_WITH. Between
# the thresholds both sides are 1.0. MARKET_BIAS_MANUAL = "long" or "short"
# forces the read for the day regardless of SPY (None = read it from SPY).
# Stacks with the per-name biases in watchlist.py.
MARKET_BIAS_SYMBOL = "SPY"
MARKET_BIAS_THRESHOLD_PCT = 0.75
MARKET_BIAS_AGAINST = 0.5
MARKET_BIAS_WITH = 1.0
MARKET_BIAS_MANUAL: str | None = None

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
    "upgraded", "upgrades", "price target raised", "to be acquired", "acquired by", "agrees to be acquired",
    "buyout", "takeover",   # deliberately NOT "to acquire": the buyer of a small company is not the story
    "contract win", "wins contract", "record revenue", "fda approval", "buyback",
    "added to s&p", "joins s&p", "multiyear deal", "multi-year deal",
]

assert abs(sum(TRANCHE_FRACTIONS) - 1.0) < 1e-9, "TRANCHE_FRACTIONS must sum to 1"
