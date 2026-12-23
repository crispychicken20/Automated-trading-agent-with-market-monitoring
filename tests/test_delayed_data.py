"""--delayed-data: paper test mode on IBKR's 15-minute-late stock bars."""

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from conftest import MARKET_HOURS, FakeBroker, crossover_bars, flat_bars

from tradebot.broker import Position
from tradebot.engine import Engine
from tradebot.report import build_report

LATE = timedelta(minutes=16)  # newest finished bar ended 16 minutes ago


def run_tick(cfg, journal, broker, now=MARKET_HOURS, delayed=True):
    broker.now = now
    cfg.crypto.enabled = False
    Engine(cfg, broker, journal, clock=lambda: now, delayed_data=delayed).tick()
    return [(e["kind"], e["message"]) for e in journal.events_on(now.date())]


def test_late_bars_are_stale_normally_but_trade_in_delayed_mode(cfg, journal):
    broker = FakeBroker({"AAA": crossover_bars()}, lag=LATE)
    assert run_tick(cfg, journal, broker, delayed=False)[0][0] == "stale"
    assert broker.orders == []
    run_tick(cfg, journal, broker)
    (symbol, _, side, qty, limit), = broker.orders
    assert (symbol, side) == ("AAA", "BUY")
    assert limit == pytest.approx(99.4 * 1.01, abs=0.01)  # 1% of room to fill
    assert qty * limit <= cfg.risk.max_position_usd  # still sized within the cap


def test_bar_still_filling_in_the_delayed_feed_is_not_decided_on(cfg, journal):
    # At a 15-minute delay this bar's last trades are only just arriving.
    broker = FakeBroker({"AAA": crossover_bars()}, lag=timedelta(minutes=14))
    run_tick(cfg, journal, broker)
    assert broker.orders == []


def test_a_feed_later_than_the_known_delay_is_still_stale(cfg, journal):
    broker = FakeBroker({"AAA": crossover_bars()}, lag=LATE + timedelta(minutes=11))
    assert run_tick(cfg, journal, broker)[0][0] == "stale"
    assert broker.orders == []


def test_no_entry_when_the_real_time_is_past_the_window(cfg, journal):
    # 15:10 ET: the signal bar closed at 14:54, but it is already the last hour.
    now = datetime(2026, 9, 29, 19, 10, tzinfo=timezone.utc)
    broker = FakeBroker({"AAA": crossover_bars()}, lag=LATE)
    events = run_tick(cfg, journal, broker, now=now)
    assert broker.orders == [] and "outside stock entry hours" in events[0][1]


def test_yesterdays_bar_after_the_open_is_not_reported(cfg, journal):
    now = datetime(2026, 9, 29, 13, 55, tzinfo=timezone.utc)  # 9:55 ET
    broker = FakeBroker({"AAA": flat_bars()}, lag=timedelta(hours=17))
    assert run_tick(cfg, journal, broker, now=now) == []


def test_stop_loss_works_on_delayed_prices(cfg, journal):
    broker = FakeBroker({"AAA": flat_bars(90.0)}, lag=LATE)
    broker.pos["AAA"] = Position("AAA", "stocks", 5, 100.0)
    run_tick(cfg, journal, broker)
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "SELL")]


def test_refused_with_live_trading_allowed(cfg, journal):
    live = dataclasses.replace(cfg, ibkr=dataclasses.replace(cfg.ibkr, allow_live=True))
    with pytest.raises(ValueError, match="paper testing"):
        Engine(live, FakeBroker(), journal, delayed_data=True)


def test_report_is_marked(cfg, journal):
    journal.clock = lambda: MARKET_HOURS
    assert "Delayed-data test run" not in build_report(journal, MARKET_HOURS.date())
    journal.event("delayed", "delayed-data test mode")
    assert "Delayed-data test run" in build_report(journal, MARKET_HOURS.date())
