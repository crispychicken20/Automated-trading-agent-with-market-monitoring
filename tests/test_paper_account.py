import time

import pytest
from conftest import MARKET_HOURS, FakeBroker, crossover_bars

from tradebot.broker import IBKRBroker
from tradebot.config import LiveAccountError, check_paper_accounts
from tradebot.engine import Engine
from tradebot.report import build_report


@pytest.mark.parametrize("accounts", [["DU1234567"], ["DF1234567", "DU7654321"]])
def test_paper_accounts_pass(accounts):
    check_paper_accounts(accounts, allow_live=False)


@pytest.mark.parametrize("accounts", [["U1234567"], ["DU1234567", "U7654321"], ["F1234567"]])
def test_live_accounts_are_refused(accounts):
    with pytest.raises(LiveAccountError, match="LIVE account"):
        check_paper_accounts(accounts, allow_live=False)


def test_unknown_account_is_refused():
    with pytest.raises(LiveAccountError, match="did not report"):
        check_paper_accounts([], allow_live=False)


def test_live_allowed_only_when_opted_in():
    check_paper_accounts(["U1234567"], allow_live=True)


def test_engine_refuses_to_trade_on_a_live_account(cfg, journal):
    broker = FakeBroker({"AAA": crossover_bars(), "BTC": crossover_bars()})
    broker.accounts = ["U1234567"]
    with pytest.raises(LiveAccountError):
        Engine(cfg, broker, journal, clock=lambda: MARKET_HOURS).run()
    assert broker.orders == []
    assert "refused to start" in build_report(journal, MARKET_HOURS.date())


class StubIB:
    def __init__(self, accounts):
        self.accounts, self.connected = accounts, False

    def connect(self, *args, **kwargs):
        self.connected = True

    def managedAccounts(self):
        return self.accounts

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False


def test_ibkr_connection_disconnects_from_a_live_account(cfg):
    broker = IBKRBroker(cfg)
    broker.ib = StubIB(["U1234567"])
    with pytest.raises(LiveAccountError):
        broker.connect()
    assert not broker.ib.connected


def test_ibkr_connection_accepts_a_paper_account(cfg):
    broker = IBKRBroker(cfg)
    broker.ib = StubIB(["DU1234567"])
    broker.connect()
    assert broker.ib.connected


# ---- IBKR data conversion (works with ib_async 2.x and 3.x) -----------------

def test_ibkr_bars_become_a_dataframe_without_polars(cfg):
    from datetime import datetime, timedelta, timezone

    from decimal import Decimal

    from ib_async import BarData

    class BarsIB(StubIB):
        def qualifyContracts(self, contract):
            return [contract]

        def reqHistoricalData(self, *args, **kwargs):
            t = datetime(2026, 12, 18, 14, 30, tzinfo=timezone.utc)
            # IBKR sends volume as a Decimal
            return [BarData(date=t + timedelta(minutes=5 * i), open=1.0, high=2.0, low=0.5,
                            close=1.5 + i, volume=Decimal("100.5") * (2 if i == 29 else 1),
                            average=1.2, barCount=7) for i in range(30)]

    broker = IBKRBroker(cfg)
    broker.ib = BarsIB(["DU1234567"])
    df = broker.bars("SPY", "stocks")
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume"]
    assert df["close"].iloc[0] == 1.5
    assert df["volume"].dtype == float
    # the strategy can do its math on IBKR's data, including the volume ratio
    from tradebot.backtest import run_backtest
    from tradebot.strategy import add_indicators, entry_signal

    entry_signal(add_indicators(df, cfg.strategy), cfg.strategy)
    run_backtest(df, cfg.strategy, cfg.risk)


def test_ibkr_empty_history_is_an_empty_frame(cfg):
    class EmptyIB(StubIB):
        def qualifyContracts(self, contract):
            return [contract]

        def reqHistoricalData(self, *args, **kwargs):
            return []

    broker = IBKRBroker(cfg)
    broker.ib = EmptyIB(["DU1234567"])
    assert broker.bars("BTC", "crypto").empty


def test_unknown_symbol_raises_a_clear_error(cfg):
    class NoneIB(StubIB):
        def qualifyContracts(self, contract):
            return [None]  # ib_async 3.x reports an unknown contract this way

    broker = IBKRBroker(cfg)
    broker.ib = NoneIB(["DU1234567"])
    with pytest.raises(RuntimeError, match="could not find contract XYZ"):
        broker.contract("XYZ", "stocks")


def test_sleep_survives_tws_going_away(cfg):
    # ib_async cancels a running ib.sleep() with ConnectionError when the socket drops.
    # That must not escape, or the engine dies instead of reconnecting.
    class DroppingIB(StubIB):
        calls = 0

        def sleep(self, seconds):
            self.calls += 1
            if self.calls == 1:
                self.connected = False
                raise ConnectionError("Socket disconnect")
            time.sleep(seconds)

    broker = IBKRBroker(cfg)
    broker.ib = DroppingIB(["DU1234567"])
    start = time.monotonic()
    broker.sleep(0.05)
    assert time.monotonic() - start >= 0.05  # still waits out the poll, no busy retry
    assert not broker.is_connected()
