import dataclasses
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from tradebot.analyze import MIN_TRADES, Market, Score, SimTrade, Variant, analyze, live_variant, simulate
from tradebot.backtest import run_backtest
from tradebot.history import download, load_history
from tradebot.hours import stock_session


def sessions(days=60, seed=1, drift=0.0, end=datetime(2026, 9, 30, tzinfo=timezone.utc)):
    """Random-walk 5-minute bars for real NYSE sessions."""
    rng = np.random.default_rng(seed)
    times, d = [], end.date()
    while days:
        if s := stock_session(d):
            times += list(pd.date_range(s[0], s[1], freq="5min", inclusive="left").tz_convert("UTC"))
            days -= 1
        d -= timedelta(days=1)
    times = sorted(times)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.002, len(times))))
    return pd.DataFrame({"date": pd.Series(times), "open": close, "high": close * 1.0005,
                         "low": close * 0.9995, "close": close,
                         "volume": rng.lognormal(10, 0.8, len(times))})


@pytest.fixture
def loose(cfg):
    cfg.risk = dataclasses.replace(cfg.risk, max_stock_day_trades_5d=999, max_trades_per_day=999,
                                   daily_loss_limit_usd=1e9)
    return cfg


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_matches_the_backtester_trade_for_trade(loose, seed):
    bars = sessions(days=25, seed=seed)
    m = loose.stocks
    slow = run_backtest(bars, loose.strategy, loose.risk, flatten_daily=True,
                        entry_hours=(m.no_entry_minutes_after_open, m.no_entry_minutes_before_close))
    fast = simulate(Market({"AAA": bars}, loose), live_variant(loose), loose, fee=1.0)
    assert len(slow.trades) > 3
    assert [t.pnl for t in fast] == pytest.approx([t.pnl for t in slow.trades])


def test_day_trade_limit_applies_across_symbols(cfg):
    bars = {s: sessions(days=40, seed=i) for i, s in enumerate("ABCDE")}
    v = Variant("trend", (5, 20, 1.0), 1.0, 2.0)
    trades = simulate(Market(bars, cfg), v, cfg, fee=1.0)
    for t in trades:
        # A few may already be open when the limit is reached, as in live trading.
        assert sum(x.day == t.day for x in trades) <= 3 + cfg.risk.max_open_positions


def test_random_prices_are_not_called_an_edge(cfg):
    for seed in (0, 10):
        result = analyze({s: sessions(days=60, seed=seed + i) for i, s in enumerate("ABC")}, cfg)
        assert "Don't" in result.verdict()


def test_newer_data_does_not_influence_the_choice(loose):
    old = sessions(days=60, seed=4)
    cut = analyze({"A": old}, loose).split
    changed = old.copy()
    newer = changed["date"].dt.tz_convert("America/New_York").dt.date >= cut
    rng = np.random.default_rng(9)
    factor = np.exp(np.cumsum(rng.normal(0, 0.004, newer.sum())))
    for col in ("open", "high", "low", "close"):
        changed.loc[newer, col] *= factor
    a, b = analyze({"A": old}, loose), analyze({"A": changed}, loose)
    assert a.best == b.best and a.train == b.train
    assert a.test != b.test


def test_score_needs_enough_trades_and_a_clear_margin():
    day = datetime(2026, 1, 2).date()
    trade = lambda p: SimTrade("A", day, p, p)
    assert Score.of([trade(5), trade(6)] * MIN_TRADES).proven
    assert not Score.of([trade(5), trade(6)] * 5).proven          # too few
    assert not Score.of([trade(50), trade(-49)] * MIN_TRADES).proven  # noise
    assert Score.of([]).trades == 0


class Source:
    """Serves 30-day slices of one long history, like IBKR."""

    def __init__(self, bars, fail_after=None):
        self.all, self.calls, self.fail_after = bars, 0, fail_after

    def bars(self, symbol, market, duration=None, end=None):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise ConnectionError("Socket disconnect")
        end = pd.Timestamp(end)
        d = self.all["date"]
        return self.all[(d < end) & (d >= end - pd.Timedelta(days=30))].copy()

    def sleep(self, seconds): pass


def fetch(source, folder, now, months=4):
    return download(source, "A", months, folder, 300, now=now, say=lambda _: None)


def test_download_walks_back_and_only_fetches_what_is_missing(tmp_path):
    bars = sessions(days=120)
    end = bars["date"].iloc[-1].to_pydatetime() + timedelta(hours=2)
    got = fetch(Source(bars), tmp_path, end)
    assert got["date"].is_monotonic_increasing and got["date"].is_unique
    want = bars[bars["date"] >= got["date"].iloc[0]]
    assert len(got) == len(want)  # no holes
    assert got["date"].iloc[0] <= pd.Timestamp(end) - pd.DateOffset(months=4) + pd.Timedelta(days=4)
    again = Source(bars)
    fetch(again, tmp_path, end)
    assert again.calls == 1


def test_interrupted_update_leaves_no_hole(tmp_path):
    bars = sessions(days=160)
    middle = bars["date"].iloc[len(bars) // 2].to_pydatetime()
    end = bars["date"].iloc[-1].to_pydatetime() + timedelta(hours=2)
    before = fetch(Source(bars), tmp_path, middle, months=1)
    with pytest.raises(ConnectionError):
        fetch(Source(bars, fail_after=1), tmp_path, end)
    assert len(load_history("A", tmp_path)) == len(before)
    got = fetch(Source(bars), tmp_path, end)
    assert len(got) == len(bars[bars["date"] >= got["date"].iloc[0]])


def test_download_skips_the_bar_that_is_still_filling(tmp_path):
    bars = sessions(days=30)
    now = bars["date"].iloc[-1].to_pydatetime() + timedelta(minutes=6)
    assert fetch(Source(bars), tmp_path, now)["date"].iloc[-1] < bars["date"].iloc[-1]
