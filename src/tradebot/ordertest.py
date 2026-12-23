"""`tradebot test-order`: buy one share on the paper account and sell it again.

Signals are rare, so this is the quick way to see that orders work with a real TWS. It uses the
same order code, risk limits and journal as the engine, and always leaves the account flat
unless it says otherwise.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

from .broker import Broker, OrderResult
from .config import Config, check_paper_accounts
from .hours import ET, stock_session
from .journal import Journal, now_utc
from .risk import AccountState, RiskManager

REASON = "test order"
# Room for the limit price: without real-time data the last price is ~15 minutes old.
LIMIT_ROOM = 0.01
# Don't start a round trip that could still be open at the close.
CLOSE_MARGIN = timedelta(minutes=5)

NOT_FILLED_HINT = (
    "Check TWS: File > Global Configuration > API > Settings must have 'Read-Only API' "
    "unchecked, and a dialog may be waiting for you to confirm the order."
)


class TestOrderError(RuntimeError):
    """The test was refused or failed; the message says what to do."""

    __test__ = False  # not a pytest class


def run_test_order(
    cfg: Config,
    broker: Broker,
    journal: Journal,
    symbol: str,
    clock: Callable[[], datetime] = now_utc,
    say: Callable[[str], None] = print,
) -> None:
    """Expects a connected broker. Raises TestOrderError when anything is not as it should be."""
    if cfg.ibkr.allow_live:
        raise TestOrderError("test orders are for paper accounts; ibkr.allow_live must be false")
    check_paper_accounts(broker.account_ids(), allow_live=False)
    if Path(cfg.engine.kill_switch_file).exists():
        raise TestOrderError(f"the {cfg.engine.kill_switch_file} file exists; delete it first")

    now = clock()
    journal.clock = clock
    session = stock_session(now.astimezone(ET).date())
    if session is None or not session[0] <= now < session[1] - CLOSE_MARGIN:
        raise TestOrderError("the stock market is closed or about to close; nothing was ordered")

    positions = broker.positions()
    if symbol in positions:
        raise TestOrderError(f"you already hold {symbol}; pick another symbol with "
                             "`tradebot test-order SYMBOL`")

    bars = broker.bars(symbol, "stocks")
    if bars.empty:
        raise TestOrderError(f"no price data for {symbol}")
    if pd.to_datetime(bars["date"].iloc[-1], utc=True) < pd.Timestamp(session[0]):
        raise TestOrderError(f"no price for {symbol} from today yet; try again about 20 minutes "
                             "after the open (delayed data)")
    price = float(bars["close"].iloc[-1])
    limit = round(price * (1 + LIMIT_ROOM), 2)

    risk = RiskManager(cfg.risk)
    day = now.date()
    equity = broker.net_liquidation()
    committed = sum(abs(p.qty) * p.avg_cost for p in positions.values())
    ok, why = risk.can_open(
        AccountState(
            open_positions=len(positions),
            trades_today=journal.filled_trade_count(day),
            daily_pnl=equity - (journal.start_of_day_equity(day) or equity),
            stock_day_trades_5d=journal.stock_day_trades(journal.business_days_ago(day, 4)),
            committed_usd=committed,
        ),
        "stocks",
    )
    if not ok:
        raise TestOrderError(f"blocked by the risk limits: {why}")
    if risk.position_size(limit, committed_usd=committed) < 1:
        raise TestOrderError(f"one share of {symbol} (~${price:,.2f}) is over your position or "
                             "budget limit; pick a cheaper symbol")

    def order(side: str, limit_price: float) -> OrderResult:
        say(f"{side} 1 {symbol}, limit ${limit_price:,.2f} ...")
        result = broker.place_limit(symbol, "stocks", side, 1, limit_price)
        journal.order("stocks", symbol, side, 1, limit_price, result.status, result.fill_price,
                      REASON, result.order_id)
        if result.filled_qty:
            say(f"  filled at ${result.fill_price:,.2f}")
        return result

    try:
        bought = order("BUY", limit)
    except ConnectionError as exc:
        raise TestOrderError(f"lost TWS while buying ({exc}). CHECK TWS for an open {symbol} "
                             "order or position") from exc
    if not bought.filled_qty:
        raise TestOrderError(f"the buy did not fill (status: {bought.status}) and was cancelled. "
                             + NOT_FILLED_HINT)
    try:
        sold = order("SELL", round(bought.fill_price * (1 - LIMIT_ROOM), 2))
    except ConnectionError as exc:
        raise TestOrderError(f"lost TWS while selling ({exc}). CHECK TWS: you may still hold "
                             f"1 share of {symbol}") from exc
    if not sold.filled_qty:
        raise TestOrderError(f"the sell did not fill (status: {sold.status}). You STILL HOLD "
                             f"1 share of {symbol}: sell it in TWS")
    say(f"Orders work. Round trip: ${sold.fill_price - bought.fill_price:+,.2f} before fees.")
