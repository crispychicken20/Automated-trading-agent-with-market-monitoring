from datetime import date, datetime, timezone

import pytest
from conftest import FakeBroker, crossover_bars, flat_bars

from tradebot.broker import Position
from tradebot.engine import Engine
from tradebot.hours import (
    in_flatten_window, stock_entry_allowed, stock_market_open, stock_session,
)

UTC = timezone.utc


def et(y, mo, d, h, mi):
    """A US Eastern wall-clock time in winter (ET = UTC-5) as a UTC datetime."""
    return datetime(y, mo, d, h + 5, mi, tzinfo=UTC)


@pytest.mark.parametrize("day", [
    date(2026, 12, 25),  # Christmas
    date(2027, 1, 1),    # New Year's Day
    date(2026, 11, 26),  # Thanksgiving
    date(2026, 4, 3),    # Good Friday
    date(2026, 6, 19),   # Juneteenth
    date(2026, 7, 3),    # Independence Day observed (July 4 is a Saturday)
    date(2026, 12, 19),  # a Saturday
])
def test_closed_days(day):
    assert stock_session(day) is None


@pytest.mark.parametrize("day", [date(2026, 12, 24), date(2026, 11, 27)])
def test_early_close_days_end_at_one(day):
    open_, close = stock_session(day)
    assert (open_.hour, open_.minute, close.hour, close.minute) == (9, 30, 13, 0)


def test_christmas_eve_hours():
    assert stock_market_open(et(2026, 12, 24, 12, 59))
    assert not stock_market_open(et(2026, 12, 24, 13, 0))
    assert in_flatten_window(et(2026, 12, 24, 12, 52), 10)
    assert not in_flatten_window(et(2026, 12, 24, 15, 52), 10)
    # entries: 30 min after the open until 60 min before the 1:00 pm close
    assert stock_entry_allowed(et(2026, 12, 24, 11, 30), 30, 60)
    assert stock_entry_allowed(et(2026, 12, 24, 12, 0), 30, 60)
    assert not stock_entry_allowed(et(2026, 12, 24, 12, 5), 30, 60)


def test_dates_beyond_the_calendar_fall_back_to_regular_weekday_hours():
    open_, close = stock_session(date(2040, 3, 14))  # a Wednesday
    assert (open_.hour, close.hour) == (9, 16)
    assert stock_session(date(2040, 3, 17)) is None  # a Sunday


def test_no_stock_trading_on_christmas_but_crypto_trades(cfg, journal):
    now = et(2026, 12, 25, 11, 0)
    broker = FakeBroker({"AAA": crossover_bars(), "BTC": crossover_bars()}, now=now)
    Engine(cfg, broker, journal, clock=lambda: now).tick()
    assert [(o[0], o[2]) for o in broker.orders] == [("BTC", "BUY")]


def test_stocks_flattened_before_the_early_close(cfg, journal):
    now = et(2026, 12, 24, 12, 52)
    broker = FakeBroker({"AAA": flat_bars(100.0)}, now=now)
    broker.pos["AAA"] = Position("AAA", "stocks", 5, 100.0)
    Engine(cfg, broker, journal, clock=lambda: now).tick()
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "SELL")]
