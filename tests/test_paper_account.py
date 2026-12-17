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
