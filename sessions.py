"""
Where today's trading day starts and ends, in New York time.

Alpaca's calendar gives the regular session (9:30 to 16:00 ET, 13:00 on half
days). With config.EXTENDED_HOURS the bot's day is wider: it starts
PRE_MARKET_HOURS_BEFORE_OPEN before the open and ends
AFTER_HOURS_HOURS_AFTER_CLOSE after the close (8:00 to 17:00 ET by default,
the hours the free data feed has prices for; Alpaca itself takes orders from
4:00 to 20:00).

Pure date arithmetic, no API calls, so it is unit tested.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import config

ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class TradingDay:
    open: datetime     # regular session, tz-aware
    close: datetime

    @classmethod
    def from_calendar(cls, cal) -> "TradingDay":
        """Alpaca's Calendar rows carry naive New York datetimes."""
        return cls(cal.open.replace(tzinfo=ET), cal.close.replace(tzinfo=ET))

    @property
    def start(self) -> datetime:
        if not config.EXTENDED_HOURS:
            return self.open
        return self.open - timedelta(hours=config.PRE_MARKET_HOURS_BEFORE_OPEN)

    @property
    def end(self) -> datetime:
        if not config.EXTENDED_HOURS:
            return self.close
        return self.close + timedelta(hours=config.AFTER_HOURS_HOURS_AFTER_CLOSE)

    def in_regular(self, now: datetime) -> bool:
        return self.open <= now < self.close

    def session_starts(self) -> list[datetime]:
        """Moments after which prices need a few minutes to settle."""
        return [self.start, self.open, self.close] if config.EXTENDED_HOURS else [self.open]

    def minutes_since_session_start(self, now: datetime) -> float:
        """Minutes since the most recent session boundary at or before now."""
        past = [s for s in self.session_starts() if s <= now]
        return (now - max(past)).total_seconds() / 60 if past else float("inf")
