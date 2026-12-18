"""US stock market hours, shared by live trading and backtests.

Holidays and early closes (1:00 pm ET on Christmas Eve, the day after Thanksgiving and
around Independence Day) come from the NYSE calendar in `exchange_calendars`. Outside the
calendar's date range (it reaches about a year ahead) regular weekday hours are assumed.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import pandas as pd

ET = ZoneInfo("America/New_York")
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)


@lru_cache(maxsize=1)
def _nyse():
    import exchange_calendars

    return exchange_calendars.get_calendar("XNYS")


@lru_cache(maxsize=4096)
def stock_session(day: date) -> tuple[datetime, datetime] | None:
    """Open and close of the NYSE session on `day` (ET), or None when the market is closed."""
    cal, ts = _nyse(), pd.Timestamp(day)
    if cal.first_session <= ts <= cal.last_session:
        if not cal.is_session(ts):
            return None
        return (cal.session_open(ts).to_pydatetime().astimezone(ET),
                cal.session_close(ts).to_pydatetime().astimezone(ET))
    if day.weekday() >= 5:
        return None
    return (datetime.combine(day, MARKET_OPEN, tzinfo=ET),
            datetime.combine(day, MARKET_CLOSE, tzinfo=ET))


def _session_for(moment: datetime) -> tuple[datetime, datetime] | None:
    return stock_session(moment.astimezone(ET).date())


def stock_market_open(now: datetime) -> bool:
    """Whether the regular session is open: closed on holidays, shorter on early-close days."""
    s = _session_for(now)
    return s is not None and s[0] <= now < s[1]


def in_flatten_window(now: datetime, minutes: int) -> bool:
    """The last `minutes` before today's close, which is 1:00 pm ET on early-close days."""
    s = _session_for(now)
    return s is not None and s[1] - timedelta(minutes=minutes) <= now < s[1]


def stock_entry_allowed(decided_at: datetime, after_open_min: int, before_close_min: int) -> bool:
    """Whether a new stock position may open at this time (the close of the signal bar).

    The first and last stretch of the session carry the day's biggest volume spikes (the
    opening auction and overnight gap, and the closing flows). They pass the volume filter
    every day without being breakouts, so new entries wait until the session settles and
    stop well before the close.
    """
    s = _session_for(decided_at)
    return (s is not None
            and s[0] + timedelta(minutes=after_open_min) <= decided_at
            <= s[1] - timedelta(minutes=before_close_min))
