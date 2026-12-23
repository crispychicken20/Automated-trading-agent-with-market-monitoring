import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import MARKET_HOURS, WEEKEND, FakeBroker, flat_bars

from tradebot.broker import OrderResult, Position
from tradebot.config import LiveAccountError
from tradebot.ordertest import TestOrderError, run_test_order


def attempt(cfg, journal, broker, now=MARKET_HOURS):
    broker.now = now
    said = []
    run_test_order(cfg, broker, journal, "AAA", clock=lambda: now, say=said.append)
    return said


@pytest.fixture
def broker():
    return FakeBroker({"AAA": flat_bars()}, lag=timedelta(minutes=16))


def test_buys_one_share_sells_it_and_journals_both(cfg, journal, broker):
    said = attempt(cfg, journal, broker)
    assert [(o[2], o[3]) for o in broker.orders] == [("BUY", 1), ("SELL", 1)]
    assert broker.pos == {} and "Orders work" in said[-1]
    rows = journal.orders_on(MARKET_HOURS.date())
    assert [(r["side"], r["reason"]) for r in rows] == [("BUY", "test order"), ("SELL", "test order")]


@pytest.mark.parametrize("now, message", [
    (WEEKEND, "closed"),
    (datetime(2026, 9, 29, 19, 56, tzinfo=timezone.utc), "about to close"),
    (datetime(2026, 9, 29, 13, 40, tzinfo=timezone.utc), "from today yet"),  # 9:40, late data
])
def test_refused_at_the_wrong_time(cfg, journal, broker, now, message):
    with pytest.raises(TestOrderError, match=message):
        attempt(cfg, journal, broker, now)
    assert broker.orders == []


def test_refused_when_already_holding_the_symbol(cfg, journal, broker):
    broker.pos["AAA"] = Position("AAA", "stocks", 5, 100.0)
    with pytest.raises(TestOrderError, match="already hold"):
        attempt(cfg, journal, broker)
    assert broker.orders == []


def test_refused_with_kill_file_live_config_or_live_account(cfg, journal, broker):
    live = dataclasses.replace(cfg, ibkr=dataclasses.replace(cfg.ibkr, allow_live=True))
    with pytest.raises(TestOrderError, match="paper"):
        attempt(live, journal, broker)
    Path(cfg.engine.kill_switch_file).touch()
    with pytest.raises(TestOrderError, match="KILL"):
        attempt(cfg, journal, broker)
    Path(cfg.engine.kill_switch_file).unlink()
    broker.accounts = ["U1234567"]
    with pytest.raises(LiveAccountError):
        attempt(cfg, journal, broker)
    assert broker.orders == []


def test_obeys_risk_limits(cfg, journal, broker):
    broker.bars_map["AAA"] = flat_bars(995.0)  # 1% of room takes it over $1,000
    with pytest.raises(TestOrderError, match="over your position"):
        attempt(cfg, journal, broker)
    broker.bars_map["AAA"] = flat_bars()
    for _ in range(cfg.risk.max_stock_day_trades_5d):
        attempt(cfg, journal, broker)
    broker.orders.clear()
    with pytest.raises(TestOrderError, match="pattern-day-trader"):
        attempt(cfg, journal, broker)
    assert broker.orders == []


@pytest.mark.parametrize("side, message", [("BUY", "Read-Only API"), ("SELL", "STILL HOLD")])
def test_unfilled_orders_are_reported(cfg, journal, broker, side, message):
    fill = broker.place_limit
    broker.place_limit = lambda sym, m, s, q, p: (
        OrderResult("Cancelled", 0, None, 1) if s == side else fill(sym, m, s, q, p))
    with pytest.raises(TestOrderError, match=message):
        attempt(cfg, journal, broker)


def test_losing_tws_mid_order_says_to_check(cfg, journal, broker):
    fill = broker.place_limit

    def drop_on_sell(sym, m, s, q, p):
        if s == "SELL":
            raise ConnectionError("Socket disconnect")
        return fill(sym, m, s, q, p)

    broker.place_limit = drop_on_sell
    with pytest.raises(TestOrderError, match="may still hold"):
        attempt(cfg, journal, broker)
