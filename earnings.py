"""
Earnings blackout.

An earnings move is a repricing, not an overreaction, and the keyword news
filter misses many of them ("shares slide after results" has no keyword in
it). So each name is simply left alone on its report day and the day after
(after-close reports move the NEXT session).

Dates come from Yahoo via yfinance, fetched once per day for the whole
watchlist, best effort: if Yahoo is down we log it and trade without the
filter rather than crash. config.EARNINGS_MANUAL lets you pin or add dates by
hand when Yahoo is wrong.
"""

import logging
from datetime import date, timedelta

import config

log = logging.getLogger("bot.earnings")

_blackout: dict[str, set[date]] = {}
_fetched_on: date | None = None


def expand(report_dates: list[date]) -> set[date]:
    """All calendar days a name is blocked for, given its report date(s)."""
    out = set()
    for d in report_dates:
        for k in range(-config.EARNINGS_DAYS_BEFORE, config.EARNINGS_DAYS_AFTER + 1):
            out.add(d + timedelta(days=k))
    return out


def _fetch_yahoo(symbol: str) -> list[date]:
    import yfinance as yf  # imported here so the pure tests do not need it
    cal = yf.Ticker(symbol).calendar
    raw = cal.get("Earnings Date", []) if isinstance(cal, dict) else []
    return [d if isinstance(d, date) else d.date() for d in raw]


def refresh(symbols: list[str], today: date) -> None:
    """Rebuild the blackout table. Cheap (about half a second per name), done once a day."""
    global _blackout, _fetched_on
    if _fetched_on == today:
        return
    table: dict[str, set[date]] = {}
    failed = []
    if config.EARNINGS_BLACKOUT:
        for sym in symbols:
            try:
                table[sym] = expand(_fetch_yahoo(sym))
            except Exception as e:
                failed.append(f"{sym} ({type(e).__name__})")
        for sym, dates in config.EARNINGS_MANUAL.items():
            table.setdefault(sym, set()).update(expand([date.fromisoformat(d) for d in dates]))
    _blackout, _fetched_on = table, today
    if failed:
        log.warning(f"earnings dates unavailable for {', '.join(failed)}; trading them unfiltered")
    soon = sorted((min(d for d in ds if d >= today), s) for s, ds in table.items() if any(d >= today for d in ds))
    if soon:
        log.info("Earnings ahead: " + ", ".join(f"{s} {d:%b %d}" for d, s in soon[:8]))
    blocked = sorted(s for s in table if today in table[s])
    if blocked:
        log.info(f"Earnings blackout today: {', '.join(blocked)}")


def blocked_today(symbol: str, today: date) -> bool:
    return today in _blackout.get(symbol, ())
