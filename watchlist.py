"""
The watchlist: only names you would be happy to hold anyway.

Each name carries a STEP, in percent. The bot scales in as the stock keeps
falling (in excess of QQQ): a first slice at 1 step down vs yesterday's close,
then one more every half step, seven slices in all (see config). Calm names
get small steps, wild names get big ones, so the ladder fits each stock.

    "TICKER": step_pct

    AAPL 1.5 -> buys at -1.5%, -2.25%, -3%, ... -6%;  stop -7.5%
    CRWV 4.0 -> buys at -4%,   -6%,    -8%, ... -16%; stop -20%

Shorts (if enabled) use the same ladder on the way up.
"""

WATCHLIST = {
    # mega cap: calm
    "AAPL": 1.5,
    "MSFT": 1.5,
    "GOOGL": 1.5,
    "AMZN": 1.5,
    "META": 2.0,
    "NVDA": 2.0,
    "TSLA": 2.5,
    # semis
    "AMD": 2.5,
    "AVGO": 2.0,
    "TSM": 2.0,
    "ARM": 3.0,
    "MU": 2.5,
    # software / cloud
    "CRM": 2.0,
    "ORCL": 2.0,
    "NOW": 2.0,
    "PLTR": 3.0,
    "SNOW": 3.0,
    "SHOP": 2.5,
    # AI infra: wild
    "NBIS": 4.0,   # Nebius
    "CRWV": 4.0,   # CoreWeave
}
