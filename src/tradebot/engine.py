"""The trading loop: fetch bars, check signals and limits, place orders, log everything."""

from __future__ import annotations

import dataclasses
import logging
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

from .broker import Broker, Position
from .config import Config, LiveAccountError, check_paper_accounts
from .hours import (
    ET, MARKET_OPEN, in_flatten_window, stock_entry_allowed, stock_market_open, stock_session,
)
from .journal import Journal, now_utc
from .report import write_report
from .risk import AccountState, RiskManager
from .strategy import add_indicators, entry_signal, exit_signal

log = logging.getLogger("tradebot")

# --delayed-data test mode. IBKR's free US stock data runs 15 minutes late; the extra minute
# makes sure a bar is really complete in the feed before it counts as finished.
STOCK_DATA_DELAY = timedelta(minutes=16)
# The market has moved since a delayed price, so limits need more room to fill.
DELAYED_SLIPPAGE_BPS = 100


def completed_bars(bars: pd.DataFrame, now: datetime, bar_seconds: int) -> pd.DataFrame:
    """Drop bars that have not finished yet.

    IBKR includes the current, still-forming bar in historical data. Its close, volume and
    the indicators built on them keep changing until the bar ends, while backtests and ML
    training only ever see finished bars. Deciding on finished bars only keeps live trading
    consistent with both.
    """
    if bars.empty:
        return bars
    ends = pd.to_datetime(bars["date"], utc=True) + pd.Timedelta(seconds=bar_seconds)
    return bars[(ends <= pd.Timestamp(now)).to_numpy()].reset_index(drop=True)


class Engine:
    def __init__(
        self,
        cfg: Config,
        broker: Broker,
        journal: Journal,
        clock: Callable[[], datetime] = now_utc,
        delayed_data: bool = False,
    ):
        if delayed_data:
            if cfg.ibkr.allow_live:
                raise ValueError("--delayed-data is for paper testing; ibkr.allow_live must be false")
            slippage = max(cfg.risk.slippage_bps, DELAYED_SLIPPAGE_BPS)
            cfg = dataclasses.replace(
                cfg, risk=dataclasses.replace(cfg.risk, slippage_bps=slippage)
            )
        self.stock_delay = STOCK_DATA_DELAY if delayed_data else timedelta(0)
        self.cfg = cfg
        self.broker = broker
        self.journal = journal
        self.journal.clock = clock  # journal days must match the engine's trading day
        self.risk = RiskManager(cfg.risk)
        self.clock = clock
        self.halted_day = None
        self.committed_usd = 0.0
        self.last_decided_bar: dict[str, pd.Timestamp] = {}
        self.stale_reported: set[tuple[str, pd.Timestamp]] = set()
        self.disconnected_since: datetime | None = None

    # ---- main loop -------------------------------------------------------

    def run(self, until_close: bool = False) -> Path | None:
        """Trade until stopped. With `until_close`, stop by itself at today's stock close,
        make sure nothing is left open and return the path of the daily report it wrote."""
        self.broker.connect()
        accounts = self.broker.account_ids()
        try:
            check_paper_accounts(accounts, self.cfg.ibkr.allow_live)
        except LiveAccountError as exc:
            self.journal.event("stop", f"refused to start: {exc}")
            self.broker.disconnect()
            raise

        session_close = None
        if until_close:
            session = stock_session(self.clock().astimezone(ET).date())
            if session is None or self.clock() >= session[1]:
                self.journal.event("stop", "no stock session left today (--until-close); nothing to do")
                log.info("no stock session left today; exiting")
                self.broker.disconnect()
                return None
            session_close = session[1]

        self.journal.event(
            "start", "engine started", config_port=self.cfg.ibkr.port, accounts=accounts,
            until=session_close.isoformat() if session_close else None,
        )
        if self.stock_delay:
            self.journal.event("delayed", "delayed-data test mode: trading on ~15-minute-old prices")
            log.warning("DELAYED-DATA TEST MODE: stock prices are ~15 min old; ignore the P&L")
        log.info("engine started; create a file named %s to stop", self.cfg.engine.kill_switch_file)
        try:
            while True:
                if self.kill_switch_on():
                    if self.ensure_connected():
                        self.flatten_all("kill switch")
                        self.journal.event("stop", "kill switch file found; flattened and stopped")
                        log.warning("kill switch: flattened all positions, stopping")
                    else:
                        self.journal.event(
                            "stop", "kill switch file found while disconnected from TWS; "
                            "could NOT flatten, check positions in TWS"
                        )
                        log.error("kill switch while disconnected: positions NOT flattened")
                    return None
                if session_close is not None and self.clock() >= session_close:
                    return self.finish_session()
                if self.ensure_connected():
                    try:
                        self.tick()
                    except Exception as exc:  # keep running; errors are journaled for the agent
                        self.journal.event("error", repr(exc), traceback=traceback.format_exc())
                        log.exception("tick failed")
                self.broker.sleep(self.cfg.engine.poll_seconds)
        except LiveAccountError as exc:
            self.journal.event("stop", f"refused to continue after reconnecting: {exc}")
            raise
        except KeyboardInterrupt:
            self.journal.event("stop", "stopped by user (positions left open)")
            log.info("stopped by user")
            return None
        finally:
            self.broker.disconnect()

    def ensure_connected(self) -> bool:
        """True when connected to TWS. Otherwise try once to reconnect (the main loop calls
        this every poll, so it keeps retrying) and journal the outage once, not every poll."""
        if self.broker.is_connected():
            return True
        now = self.clock()
        if self.disconnected_since is None:
            self.disconnected_since = now
            self.journal.event("disconnected", "lost connection to TWS; retrying every poll")
            log.warning("lost connection to TWS; retrying every %ss", self.cfg.engine.poll_seconds)
        try:
            self.broker.disconnect()
            self.broker.connect()
        except LiveAccountError:
            raise
        except Exception as exc:
            log.info("reconnect failed: %r", exc)
            return False
        # Whatever answered might be a different login; it must still be a paper account.
        check_paper_accounts(self.broker.account_ids(), self.cfg.ibkr.allow_live)
        minutes = (now - self.disconnected_since).total_seconds() / 60
        self.journal.event("reconnected", f"reconnected to TWS after {minutes:.0f} min")
        log.info("reconnected to TWS after %.0f min", minutes)
        self.disconnected_since = None
        return True

    def finish_session(self) -> Path:
        """End of an --until-close run: nothing may be left open overnight unwatched."""
        try:
            if self.ensure_connected():
                self.flatten_all("end of session")  # stocks were flattened before the close
            else:
                self.journal.event(
                    "error", "session ended while disconnected from TWS; could not check "
                    "for open positions"
                )
        except LiveAccountError:
            raise
        except Exception as exc:
            self.journal.event("error", f"end-of-session flatten failed: {exc!r}",
                               traceback=traceback.format_exc())
            log.exception("end-of-session flatten failed")
        self.journal.event("stop", "stock session over (--until-close)")
        path = write_report(self.journal, self.clock().date(), self.cfg.engine.reports_dir)
        log.info("session over; report written to %s", path)
        return path

    def kill_switch_on(self) -> bool:
        return Path(self.cfg.engine.kill_switch_file).exists()

    # ---- one iteration ---------------------------------------------------

    def tick(self) -> None:
        now = self.clock()
        day = now.date()

        equity = self.broker.net_liquidation()
        self.journal.equity(equity, day)
        daily_pnl = equity - (self.journal.start_of_day_equity(day) or equity)
        positions = self.broker.positions()

        if self.risk.daily_loss_breached(daily_pnl):
            if self.halted_day != day:
                self.halted_day = day
                self.journal.event(
                    "halt", f"daily loss limit breached ({daily_pnl:.2f}); flattening", pnl=daily_pnl
                )
                log.warning("daily loss limit breached (%.2f), flattening", daily_pnl)
            self.flatten_all("daily loss limit", positions)
            return

        open_count = len(positions)
        self.committed_usd = sum(abs(p.qty) * p.avg_cost for p in positions.values())
        for market in ("stocks", "crypto"):
            mcfg = self.cfg.market(market)
            if not mcfg.enabled:
                continue
            for symbol in mcfg.symbols:
                pos = positions.get(symbol)
                if pos and pos.market != market:
                    pos = None
                opened = self.handle_symbol(symbol, market, pos, now, day, daily_pnl, open_count)
                open_count += opened

    def handle_symbol(self, symbol, market, pos, now, day, daily_pnl, open_count) -> int:
        """Returns the change in open position count (1 if a position was opened, -1 if closed)."""
        mcfg = self.cfg.market(market)
        if market == "stocks":
            if not stock_market_open(now):
                return 0
            if in_flatten_window(now, mcfg.flatten_minutes_before_close):
                if pos:
                    return -1 if self.close(pos, "end-of-day flatten") else 0
                return 0

        raw = self.broker.bars(symbol, market)
        if raw.empty:
            return 0
        # The latest traded price (possibly from the forming bar) sets order prices;
        # buy and sell decisions use finished bars only.
        price = float(raw["close"].iloc[-1])
        delay = self.stock_delay if market == "stocks" else timedelta(0)
        data_now = now - delay  # the moment the newest data describes
        bars = completed_bars(raw, data_now, mcfg.bar_seconds)
        if bars.empty:
            return 0
        bar_len = pd.Timedelta(seconds=mcfg.bar_seconds)
        bar_start = pd.to_datetime(bars["date"].iloc[-1], utc=True)
        if pd.Timestamp(data_now) - (bar_start + bar_len) > 2 * bar_len:
            self.report_stale(symbol, market, bar_start, now)
            return 0
        # The loop polls more often than bars finish: decide once per finished bar.
        if self.last_decided_bar.get(symbol) == bar_start:
            return 0
        self.last_decided_bar[symbol] = bar_start
        df = add_indicators(bars, self.cfg.strategy)

        if pos:
            sig = exit_signal(df, pos.avg_cost, self.cfg.strategy, self.cfg.risk)
            if sig.action == "sell":
                return -1 if self.close(pos, sig.reason, price) else 0
            return 0

        sig = entry_signal(df, self.cfg.strategy)
        if sig.action != "buy":
            return 0
        decided_at = (bar_start + bar_len).to_pydatetime()
        # With delayed data the order goes in well after the bar, so check that time too.
        if market == "stocks" and not all(
            stock_entry_allowed(
                t, mcfg.no_entry_minutes_after_open, mcfg.no_entry_minutes_before_close
            )
            for t in ((decided_at, now) if delay else (decided_at,))
        ):
            self.journal.event(
                "blocked", "buy signal blocked: outside stock entry hours", symbol,
                signal=sig.reason,
            )
            return 0
        state = AccountState(
            open_positions=open_count,
            trades_today=self.journal.filled_trade_count(day),
            daily_pnl=daily_pnl,
            stock_day_trades_5d=self.journal.stock_day_trades(
                self.journal.business_days_ago(day, 4)
            ),
            committed_usd=self.committed_usd,
        )
        ok, why = self.risk.can_open(state, market)
        if not ok:
            self.journal.event("blocked", f"buy signal blocked: {why}", symbol, signal=sig.reason)
            return 0
        # Size on the limit price so the position never exceeds max_position_usd
        # or the remaining total budget.
        limit = self.risk.limit_price("BUY", price)
        qty = self.risk.position_size(limit, mcfg.qty_decimals, self.committed_usd)
        if qty <= 0:
            self.journal.event(
                "blocked",
                f"position size is zero at price {price} "
                f"(remaining budget ${self.risk.remaining_budget(self.committed_usd):,.2f})",
                symbol,
            )
            return 0
        if not self.order(symbol, market, "BUY", qty, price, sig.reason):
            return 0
        self.committed_usd += qty * limit
        return 1

    def report_stale(self, symbol, market, bar_start, now) -> None:
        """Journal once per symbol and bar when the newest finished bar is too old to act on.
        Right after the stock open the newest bar is yesterday's last one; that is expected."""
        if (symbol, bar_start) in self.stale_reported:
            return
        if market == "stocks":
            opened = datetime.combine(now.astimezone(ET).date(), MARKET_OPEN, tzinfo=ET)
            quiet = timedelta(seconds=3 * self.cfg.market(market).bar_seconds)
            if now - opened < quiet + self.stock_delay:
                return
        self.stale_reported.add((symbol, bar_start))
        self.journal.event(
            "stale",
            f"no fresh bars: newest finished bar started {bar_start:%Y-%m-%d %H:%M} UTC",
            symbol,
        )

    # ---- orders ----------------------------------------------------------

    def close(self, pos: Position, reason: str, price: float | None = None) -> bool:
        if price is None:
            bars = self.broker.bars(pos.symbol, pos.market)
            price = float(bars["close"].iloc[-1]) if not bars.empty else pos.avg_cost
        if not self.order(pos.symbol, pos.market, "SELL", abs(pos.qty), price, reason):
            return False
        self.committed_usd = max(0.0, self.committed_usd - abs(pos.qty) * pos.avg_cost)
        return True

    def order(self, symbol, market, side, qty, price, reason) -> bool:
        limit = self.risk.limit_price(side, price)
        log.info("%s %s %s @ %.2f (%s)", side, qty, symbol, limit, reason)
        result = self.broker.place_limit(symbol, market, side, qty, limit)
        self.journal.order(
            market, symbol, side, qty, limit, result.status, result.fill_price, reason,
            result.order_id,
        )
        return result.status == "Filled"

    def flatten_all(self, reason: str, positions: dict[str, Position] | None = None) -> None:
        positions = self.broker.positions() if positions is None else positions
        for pos in positions.values():
            if pos.market == "crypto" or stock_market_open(self.clock()):
                self.close(pos, reason)
            else:
                self.journal.event(
                    "blocked", "cannot flatten stock outside market hours", pos.symbol
                )
