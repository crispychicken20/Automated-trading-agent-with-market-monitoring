from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from conftest import FakeBroker, crossover_bars, flat_bars, make_bars

from tradebot.backtest import run_backtest
from tradebot.broker import Position
from tradebot.engine import Engine
from tradebot.hours import stock_entry_allowed
from tradebot.report import build_report

UTC = timezone.utc
# Tuesday 2026-09-29 is on daylight time (ET = UTC-4)
SEP_0945_ET = datetime(2026, 9, 29, 13, 45, tzinfo=UTC)
SEP_1510_ET = datetime(2026, 9, 29, 19, 10, tzinfo=UTC)


@pytest.mark.parametrize("et_hhmm,allowed", [
    ("09:35", False), ("09:55", False), ("10:00", True), ("12:30", True),
    ("15:00", True), ("15:05", False), ("15:55", False),
])
def test_entry_window_in_winter(et_hhmm, allowed):
    h, m = map(int, et_hhmm.split(":"))
    # Friday 2026-12-18 is on standard time (ET = UTC-5)
    t = datetime(2026, 12, 18, h + 5, m, tzinfo=UTC)
    assert stock_entry_allowed(t, 30, 60) is allowed


def test_entry_window_in_summer():
    assert not stock_entry_allowed(SEP_0945_ET, 30, 60)
    assert stock_entry_allowed(SEP_0945_ET + timedelta(minutes=15), 30, 60)  # 10:00 ET


def test_window_can_be_turned_off():
    assert stock_entry_allowed(SEP_0945_ET, 0, 0)


@pytest.mark.parametrize("now", [SEP_0945_ET, SEP_1510_ET])
def test_no_new_stock_positions_at_the_edges_of_the_day(cfg, journal, now):
    broker = FakeBroker({"AAA": crossover_bars(), "BTC": crossover_bars()}, now=now)
    Engine(cfg, broker, journal, clock=lambda: now).tick()
    # crypto trades around the clock, so only the stock entry is held back
    assert [(o[0], o[2]) for o in broker.orders] == [("BTC", "BUY")]
    report = build_report(journal, now.date())
    assert "outside stock entry hours" in report


def test_exits_still_happen_inside_the_window(cfg, journal):
    broker = FakeBroker({"AAA": flat_bars(95.0)}, now=SEP_0945_ET)
    broker.pos["AAA"] = Position("AAA", "stocks", 10, 100.0)
    Engine(cfg, broker, journal, clock=lambda: SEP_0945_ET).tick()
    assert broker.orders[0][:3] == ("AAA", "stocks", "SELL")


def crossover_then_rally(signal_bar_start_utc):
    bars = pd.concat(
        [crossover_bars(), make_bars([99.4 + 0.5 * i for i in range(1, 15)])], ignore_index=True
    )
    n_before = len(crossover_bars()) - 1
    start = signal_bar_start_utc - timedelta(minutes=5 * n_before)
    bars["date"] = pd.date_range(start, periods=len(bars), freq="5min")
    return bars


def test_backtest_skips_late_day_entries(cfg):
    late = crossover_then_rally(datetime(2026, 12, 18, 20, 40, tzinfo=UTC))  # 15:40 ET
    assert len(run_backtest(late, cfg.strategy, cfg.risk).trades) == 1
    assert run_backtest(late, cfg.strategy, cfg.risk, entry_hours=(30, 60)).trades == []


def test_backtest_keeps_midday_entries(cfg):
    midday = crossover_then_rally(datetime(2026, 12, 18, 16, 0, tzinfo=UTC))  # 11:00 ET
    assert len(run_backtest(midday, cfg.strategy, cfg.risk, entry_hours=(30, 60)).trades) == 1
