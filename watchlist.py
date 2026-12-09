"""
The watchlist: only names you would be happy to hold anyway.

Each name carries a STEP, in percent, and two BIASES. The bot scales in as the
stock keeps falling (in excess of QQQ): a first slice at 1 step down vs
yesterday's close, then one more every half step, seven slices in all (see
config). Calm names get small steps, wild names get big ones, so the ladder
fits each stock.

    "TICKER": n(step_pct, long=1.0, short=1.0)

    AAPL n(1.5) -> buys at -1.5%, -2.25%, -3%, ... -6%;  stop -7.5%
    NBIS n(4.0) -> buys at -4%,   -6%,    -8%, ... -16%; stop -20%

The biases scale the per-name budget for each side, by hand:

    n(2.0, short=0.5)   shorts at half size, longs at full
    n(3.0, short=0)     never short this name
    n(2.0, long=1.5)    buy dips in it 50% bigger than the standard budget

They stack with the S&P tape bias in config (MARKET_BIAS_*).
Shorts (if enabled) use the same ladder on the way up.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Name:
    step: float         # ladder step, percent
    long: float = 1.0   # budget multiplier for buying its dips; 0 = never
    short: float = 1.0  # budget multiplier for shorting its spikes; 0 = never


def n(step: float, long: float = 1.0, short: float = 1.0) -> Name:
    return Name(step, long, short)


WATCHLIST: dict[str, Name] = {
    # mega cap: calm
    "AAPL": n(1.5),
    "MSFT": n(1.5),
    "GOOGL": n(1.5),
    "AMZN": n(1.5),
    "META": n(2.0),
    "NVDA": n(2.0),
    "TSLA": n(2.5),
    # semis
    "AMD": n(2.5),
    "AVGO": n(2.0),
    "TSM": n(2.0),
    "ARM": n(3.0),
    "MU": n(2.5),
    "INTC": n(2.5),
    "MRVL": n(3.0),
    # software / cloud
    "PLTR": n(3.0),
    "SNOW": n(3.0),
    "SHOP": n(2.5),
    # AI infra: wild
    "NBIS": n(4.0),   # Nebius
    "ANT": n(4.0),    # Anthropic, listed Nov 2026: ~6% average daily move so far
    "SPCX": n(3.0),   # SpaceX, listed 2026: ~3% average daily move
}

# How headlines name each company. The keyword news filter only counts a
# headline that mentions the ticker or one of these; sector stories tagged to
# the ticker by Alpaca (a rival's chip news tagged MU) are left to Claude.
ALIASES: dict[str, list[str]] = {
    "AAPL": ["Apple"], "MSFT": ["Microsoft"], "GOOGL": ["Google", "Alphabet"], "AMZN": ["Amazon"],
    "META": ["Meta", "Facebook"], "NVDA": ["Nvidia"], "TSLA": ["Tesla"],
    "AMD": ["AMD", "Advanced Micro"], "AVGO": ["Broadcom"], "TSM": ["TSMC", "Taiwan Semi"], "ARM": ["Arm Holdings", "Arm"],
    "MU": ["Micron"], "INTC": ["Intel"], "MRVL": ["Marvell"],
    "PLTR": ["Palantir"], "SNOW": ["Snowflake"], "SHOP": ["Shopify"], "NBIS": ["Nebius"],
    "ANT": ["Anthropic"], "SPCX": ["SpaceX", "Space Exploration"],
}

for _sym, _n in WATCHLIST.items():
    assert _n.step > 0 and _n.long >= 0 and _n.short >= 0, f"{_sym}: bad step or bias"
