"""The main loop: --until-close and reconnecting to TWS. Time advances with each poll."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import FakeBroker, flat_bars

from tradebot.broker import Position
from tradebot.config import LiveAccountError
from tradebot.engine import Engine

UTC = timezone.utc
# Tuesday 2026-09-29 (EDT, UTC-4): 15:40 ET, then the 16:00 close
LATE_AFTERNOON = datetime(2026, 9, 29, 19, 40, tzinfo=UTC)
CLOSE = datetime(2026, 9, 29, 20, 0, tzinfo=UTC)
MIDDAY = datetime(2026, 9, 29, 15, 0, tzinfo=UTC)


class LoopBroker(FakeBroker):
    """Each sleep advances the shared clock by the poll interval.

    `outage` maps poll numbers to the number of reconnect attempts that fail when the
    connection drops at that poll. `kill_at` creates the kill-switch file at that poll.
    """

    def __init__(self, *args, outage=None, kill_at=None, kill_file=None, **kw):
        super().__init__(*args, **kw)
        self.polls = 0
        self.connected = True
        self.failing_connects = 0
        self.outage = outage or {}
        self.kill_at, self.kill_file = kill_at, kill_file
        self.ticked_at = []
        self.reconnect_accounts = None

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.polls += 1
        self.now += timedelta(seconds=seconds)
        if self.polls in self.outage:
            self.connected = False
            self.failing_connects = self.outage[self.polls]
        if self.kill_at == self.polls:
            Path(self.kill_file).touch()
        if self.polls > 500:
            raise AssertionError("loop never stopped")

    def is_connected(self):
        return self.connected

    def connect(self):
        if self.failing_connects:
            self.failing_connects -= 1
            raise ConnectionRefusedError("TWS not answering")
        if self.reconnect_accounts and self.polls:
            self.accounts = self.reconnect_accounts
        self.connected = True

    def disconnect(self):
        self.connected = False

    def net_liquidation(self):
        self.ticked_at.append(self.polls)
        return super().net_liquidation()


def make(cfg, journal, broker):
    return Engine(cfg, broker, journal, clock=broker.clock)


def kinds(journal):
    return [e["kind"] for e in journal.events_on(journal.clock().date())]


# ---- --until-close -----------------------------------------------------------

def test_until_close_flattens_stops_and_writes_report(cfg, journal):
    broker = LoopBroker({"AAA": flat_bars()}, now=LATE_AFTERNOON)
    broker.pos["AAA"] = Position("AAA", "stocks", 10, 100.0)
    report = make(cfg, journal, broker).run(until_close=True)

    assert broker.now == CLOSE  # stopped at the close, not later
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "SELL")]  # flatten window
    assert broker.pos == {}
    assert report == Path(cfg.engine.reports_dir) / "2026-09-29.md"
    assert report.exists()
    events = journal.events_on(CLOSE.date())
    assert events[-1]["kind"] == "stop" and "session over" in events[-1]["message"]


def test_until_close_closes_crypto_at_the_end(cfg, journal):
    broker = LoopBroker({"BTC": flat_bars()}, now=CLOSE - timedelta(minutes=2))
    broker.pos["BTC"] = Position("BTC", "crypto", 0.01, 100.0)
    make(cfg, journal, broker).run(until_close=True)
    assert [(o[0], o[2], o[3]) for o in broker.orders] == [("BTC", "SELL", 0.01)]
    assert any(o["reason"] == "end of session" for o in journal.orders_on(CLOSE.date()))


@pytest.mark.parametrize("now", [
    datetime(2026, 12, 25, 15, 0, tzinfo=UTC),  # Christmas
    datetime(2026, 12, 19, 15, 0, tzinfo=UTC),  # Saturday
    CLOSE + timedelta(minutes=5),               # after today's close
])
def test_until_close_exits_right_away_without_a_session(cfg, journal, now):
    broker = LoopBroker({"AAA": flat_bars()}, now=now)
    assert make(cfg, journal, broker).run(until_close=True) is None
    assert broker.polls == 0 and broker.orders == [] and broker.ticked_at == []
    assert "no stock session" in journal.events_on(now.date())[-1]["message"]


def test_until_close_respects_christmas_eve_early_close(cfg, journal):
    start = datetime(2026, 12, 24, 17, 30, tzinfo=UTC)  # 12:30 ET; closes 13:00 ET
    broker = LoopBroker({"AAA": flat_bars()}, now=start)
    make(cfg, journal, broker).run(until_close=True)
    assert broker.now == datetime(2026, 12, 24, 18, 0, tzinfo=UTC)


# ---- reconnecting ------------------------------------------------------------

def test_reconnects_and_skips_ticks_while_disconnected(cfg, journal):
    # Drops at poll 3; the next two reconnect attempts (polls 3, 4) fail, poll 5 succeeds.
    broker = LoopBroker({"AAA": flat_bars()}, now=MIDDAY, outage={3: 2},
                        kill_at=8, kill_file=cfg.engine.kill_switch_file)
    make(cfg, journal, broker).run()

    assert broker.ticked_at == [0, 1, 2, 5, 6, 7]
    assert kinds(journal).count("disconnected") == 1  # journaled once, not every poll
    reconnected = [e for e in journal.events_on(MIDDAY.date()) if e["kind"] == "reconnected"]
    assert len(reconnected) == 1 and "after 2 min" in reconnected[0]["message"]

    from tradebot.report import build_report
    report = build_report(journal, MIDDAY.date())
    assert "Disconnections from TWS: 1" in report
    assert "**reconnected**" in report


def test_reconnect_to_a_live_account_is_refused(cfg, journal):
    broker = LoopBroker({"AAA": flat_bars()}, now=MIDDAY, outage={2: 0})
    broker.reconnect_accounts = ["U7654321"]
    with pytest.raises(LiveAccountError):
        make(cfg, journal, broker).run()
    assert broker.ticked_at == [0, 1]  # nothing ran on the live login
    assert not broker.connected
    last = journal.events_on(MIDDAY.date())[-1]
    assert last["kind"] == "stop" and "refused" in last["message"]


def test_kill_switch_while_disconnected_stops_without_flattening(cfg, journal):
    broker = LoopBroker({"AAA": flat_bars()}, now=MIDDAY, outage={1: 999},
                        kill_at=3, kill_file=cfg.engine.kill_switch_file)
    broker.pos["AAA"] = Position("AAA", "stocks", 10, 100.0)
    make(cfg, journal, broker).run()
    assert broker.orders == []
    last = journal.events_on(MIDDAY.date())[-1]
    assert last["kind"] == "stop" and "could NOT flatten" in last["message"]


def test_kill_switch_reconnects_first_to_flatten(cfg, journal):
    broker = LoopBroker({"AAA": flat_bars()}, now=MIDDAY, outage={2: 0},
                        kill_at=2, kill_file=cfg.engine.kill_switch_file)
    broker.pos["AAA"] = Position("AAA", "stocks", 10, 100.0)
    make(cfg, journal, broker).run()
    assert [(o[0], o[2]) for o in broker.orders] == [("AAA", "SELL")]


def test_cli_run_exits_3_when_tws_is_not_running(monkeypatch, tmp_path):
    import tradebot.broker as broker_mod
    from tradebot import cli

    class NoTWS:
        def __init__(self, cfg): pass
        def connect(self): raise ConnectionRefusedError("connection refused")
        def disconnect(self): pass

    monkeypatch.setattr(broker_mod, "IBKRBroker", NoTWS)
    monkeypatch.chdir(tmp_path)
    cfg_src = Path(__file__).resolve().parents[1] / "config.yaml"
    (tmp_path / "config.yaml").write_text(cfg_src.read_text())
    assert cli.main(["run", "--until-close"]) == cli.EXIT_NO_TWS


def test_cli_log_file_gets_the_log_lines(monkeypatch, tmp_path):
    import tradebot.broker as broker_mod
    from tradebot import cli

    class NoTWS:
        def __init__(self, cfg): pass
        def connect(self): raise ConnectionRefusedError("connection refused")

    monkeypatch.setattr(broker_mod, "IBKRBroker", NoTWS)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(
        (Path(__file__).resolve().parents[1] / "config.yaml").read_text())
    log = tmp_path / "logs" / "run.log"

    cli.main(["--log-file", str(log), "run"])
    import logging
    logging.getLogger("tradebot").info("hello from the bot")
    for h in logging.getLogger().handlers:
        h.flush()
    assert "hello from the bot" in log.read_text(encoding="utf-8")
