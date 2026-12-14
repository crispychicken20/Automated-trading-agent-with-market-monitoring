import pandas as pd
from conftest import MARKET_HOURS, NEAR_CLOSE, WEEKEND, FakeBroker, crossover_bars, flat_bars

from tradebot.broker import Position
from tradebot.engine import Engine
from tradebot.report import build_report


def engine(cfg, journal, broker, now):
    broker.now = now
    return Engine(cfg, broker, journal, clock=lambda: now)


def test_buys_on_signal_during_market_hours(cfg, journal):
    broker = FakeBroker({"AAA": crossover_bars(), "BTC": crossover_bars()})
    engine(cfg, journal, broker, MARKET_HOURS).tick()
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "BUY"), ("BTC", "BUY")]
    assert broker.orders[0][3] == 10  # whole shares
    assert broker.orders[1][3] == 10.0502  # $1000 at 99.50, 4 decimals


def test_stocks_skipped_on_weekend_but_crypto_trades(cfg, journal):
    broker = FakeBroker({"AAA": crossover_bars(), "BTC": crossover_bars()})
    engine(cfg, journal, broker, WEEKEND).tick()
    assert [o[0] for o in broker.orders] == ["BTC"]


def test_stop_loss_closes_position(cfg, journal):
    broker = FakeBroker({"AAA": flat_bars(95.0)})
    broker.pos["AAA"] = Position("AAA", "stocks", 10, 100.0)
    engine(cfg, journal, broker, MARKET_HOURS).tick()
    assert broker.orders[0][:4] == ("AAA", "stocks", "SELL", 10)
    assert "stop-loss" in journal.orders_on(MARKET_HOURS.date())[0]["reason"]


def test_stocks_flattened_before_close_and_no_new_entries(cfg, journal):
    broker = FakeBroker({"AAA": flat_bars(100.0), "ZZZ": crossover_bars()})
    cfg.stocks.symbols = ["AAA", "ZZZ"]
    broker.pos["AAA"] = Position("AAA", "stocks", 5, 100.0)
    engine(cfg, journal, broker, NEAR_CLOSE).tick()
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "SELL")]


def test_daily_loss_limit_flattens_and_halts(cfg, journal):
    broker = FakeBroker({"BTC": crossover_bars()})
    broker.pos["BTC"] = Position("BTC", "crypto", 0.01, 100.0)
    eng = engine(cfg, journal, broker, MARKET_HOURS)
    eng.tick()  # records start-of-day equity 100000
    broker.orders.clear()
    broker.pos["BTC"] = Position("BTC", "crypto", 0.01, 100.0)
    broker.equity = 99_600
    eng.tick()
    assert [(o[0], o[2]) for o in broker.orders] == [("BTC", "SELL")]
    eng.tick()  # still halted: no new buy despite the signal
    assert len(broker.orders) == 1
    assert "Halts: 1" in build_report(journal, MARKET_HOURS.date())


def test_max_open_positions_blocks_entry(cfg, journal):
    cfg.risk.max_open_positions = 1
    broker = FakeBroker({"AAA": crossover_bars(), "BTC": crossover_bars()})
    engine(cfg, journal, broker, MARKET_HOURS).tick()
    assert [o[0] for o in broker.orders] == ["AAA"]
    assert "Blocked signals: 1" in build_report(journal, MARKET_HOURS.date())


def test_kill_switch_flattens_and_stops(cfg, journal, tmp_path):
    broker = FakeBroker()
    broker.pos["BTC"] = Position("BTC", "crypto", 0.01, 100.0)
    broker.bars_map["BTC"] = flat_bars()
    (tmp_path / "KILL").touch()
    engine(cfg, journal, broker, MARKET_HOURS).run()
    assert [(o[0], o[2]) for o in broker.orders] == [("BTC", "SELL")]


def test_errors_are_journaled_and_loop_continues(cfg, journal, tmp_path):
    class Flaky(FakeBroker):
        calls = 0

        def net_liquidation(self):
            raise ConnectionError("lost connection")

        def sleep(self, seconds):
            (tmp_path / "KILL").touch()

    engine(cfg, journal, Flaky(), MARKET_HOURS).run()
    assert "Errors: 1" in build_report(journal, MARKET_HOURS.date())


# ---- decisions use finished bars only ---------------------------------------

def test_completed_bars_drops_the_forming_bar():
    from datetime import timedelta

    from conftest import make_bars

    from tradebot.engine import completed_bars

    bars = make_bars([1.0, 2.0, 3.0])
    bars["date"] = pd.date_range("2026-09-29 14:45", periods=3, freq="5min", tz="UTC")
    now = MARKET_HOURS  # 15:00: the 14:55 bar has just finished, nothing is forming
    assert len(completed_bars(bars, now, 300)) == 3
    assert len(completed_bars(bars, now - timedelta(minutes=2), 300)) == 2


def test_no_trade_on_a_crossover_that_only_exists_in_the_forming_bar(cfg, journal):
    from datetime import timedelta

    cfg.crypto.enabled = False
    broker = FakeBroker({"AAA": crossover_bars()}, lag=timedelta(minutes=-3))
    clock = {"now": MARKET_HOURS}
    eng = Engine(cfg, broker, journal, clock=lambda: clock["now"])
    eng.tick()
    assert broker.orders == []  # the crossover bar is still forming

    clock["now"] = broker.now = MARKET_HOURS + timedelta(minutes=3)
    broker.lag = timedelta(0)  # same bars, and now the last one has finished
    eng.tick()
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "BUY")]


def test_decides_once_per_finished_bar(cfg, journal):
    cfg.crypto.enabled = False
    cfg.risk.max_open_positions = 0  # every buy signal gets blocked and journaled
    broker = FakeBroker({"AAA": crossover_bars()})
    eng = engine(cfg, journal, broker, MARKET_HOURS)
    eng.tick()
    eng.tick()  # a second poll inside the same bar
    assert "Blocked signals: 1" in build_report(journal, MARKET_HOURS.date())


def test_stale_bars_are_not_traded_and_are_reported(cfg, journal):
    from datetime import timedelta

    cfg.crypto.enabled = False
    broker = FakeBroker({"AAA": crossover_bars()}, lag=timedelta(minutes=30))
    eng = engine(cfg, journal, broker, MARKET_HOURS)
    eng.tick()
    eng.tick()
    assert broker.orders == []
    assert "Stale data warnings: 1" in build_report(journal, MARKET_HOURS.date())


def test_yesterdays_bars_at_the_open_are_skipped_quietly(cfg, journal):
    from datetime import timedelta

    from conftest import OPEN

    cfg.crypto.enabled = False
    broker = FakeBroker({"AAA": crossover_bars()}, lag=timedelta(hours=17, minutes=30))
    engine(cfg, journal, broker, OPEN + timedelta(minutes=2)).tick()
    assert broker.orders == []
    assert "Stale data warnings: 0" in build_report(journal, OPEN.date())
