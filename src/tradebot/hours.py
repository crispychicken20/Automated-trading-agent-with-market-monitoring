"""US stock market hours, shared by live trading and backtests."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)


def stock_market_open(now: datetime) -> bool:
    """Regular US trading hours. Exchange holidays are not modelled; IBKR simply returns
    no fresh bars on those days, so no crossover can trigger."""
    et = now.astimezone(ET)
    return et.weekday() < 5 and MARKET_OPEN <= et.time() < MARKET_CLOSE


def in_flatten_window(now: datetime, minutes: int) -> bool:
    et = now.astimezone(ET)
    cutoff = (datetime.combine(et.date(), MARKET_CLOSE) - timedelta(minutes=minutes)).time()
    return et.weekday() < 5 and cutoff <= et.time() < MARKET_CLOSE


def stock_entry_allowed(decided_at: datetime, after_open_min: int, before_close_min: int) -> bool:
    """Whether a new stock position may open at this time (the close of the signal bar).

    The first and last stretch of the session carry the day's biggest volume spikes (the
    opening auction and overnight gap, and the closing flows). They pass the volume filter
    every day without being breakouts, so new entries wait until the session settles and
    stop well before the close.
    """
    et = decided_at.astimezone(ET)
    day = et.date()
    start = datetime.combine(day, MARKET_OPEN, tzinfo=ET) + timedelta(minutes=after_open_min)
    end = datetime.combine(day, MARKET_CLOSE, tzinfo=ET) - timedelta(minutes=before_close_min)
    return start <= et <= end
