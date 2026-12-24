"""`tradebot` command line."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import LiveAccountError, load_config
from .journal import Journal, now_utc


# `tradebot run` exit code when TWS could not be reached at start, so a scheduler can retry
# (a refused live account exits 1 and must not be retried).
EXIT_NO_TWS = 3
HISTORY_DIR = "data/history"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tradebot", description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--log-file", help="also append log lines to this file")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="connect to IBKR and print account, positions and config")
    run = sub.add_parser("run", help="start the trading loop")
    run.add_argument(
        "--until-close", action="store_true",
        help="stop by itself at today's stock close, flatten and write the daily report "
             "(exits right away on weekends and market holidays)",
    )
    run.add_argument(
        "--delayed-data", action="store_true",
        help="paper test mode for accounts without real-time stock data: trade on IBKR's "
             "15-minute-delayed prices (the P&L is not meaningful)",
    )
    order = sub.add_parser(
        "test-order", help="buy one share on the paper account and sell it, to check orders work"
    )
    order.add_argument("symbol", nargs="?", help="default: the first stock in config.yaml")
    rep = sub.add_parser("report", help="write the daily report")
    rep.add_argument("--day", help="YYYY-MM-DD (default: today, UTC)")

    bt = sub.add_parser("backtest", help="backtest the strategy")
    bt.add_argument("csv", nargs="?", help="CSV with date,open,high,low,close,volume")
    bt.add_argument("--ibkr", metavar="SYMBOL", help="pull history from IBKR instead of a CSV")
    bt.add_argument("--market", choices=["stocks", "crypto"], default="stocks")
    bt.add_argument("--duration", default="30 D", help='IBKR duration, e.g. "30 D"')
    bt.add_argument("--fee", type=float, default=1.0, help="fee per order in dollars")

    hist = sub.add_parser("history", help="download months of price history from IBKR")
    hist.add_argument("symbols", nargs="*", help="default: the stocks in config.yaml")
    hist.add_argument("--months", type=int, default=12)

    ana = sub.add_parser("analyze", help="test the strategy and variations on that history")
    ana.add_argument("symbols", nargs="*", help="default: the stocks in config.yaml")
    ana.add_argument("--fee", type=float, default=1.0, help="fee per order in dollars")

    args = parser.parse_args(argv)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if args.log_file:
        Path(args.log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers,
        force=True,
    )
    cfg = load_config(args.config)

    if args.command == "check":
        return cmd_check(cfg)
    if args.command == "run":
        from .broker import IBKRBroker
        from .engine import Engine

        try:
            report = Engine(
                cfg, IBKRBroker(cfg), Journal(cfg.engine.journal_path),
                delayed_data=args.delayed_data,
            ).run(until_close=args.until_close)
        except ValueError as exc:
            print(f"Refusing to start: {exc}", file=sys.stderr)
            return 1
        except LiveAccountError as exc:
            logging.getLogger("tradebot").error("refusing to start: %s", exc)
            print(f"Refusing to start: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:
            logging.getLogger("tradebot").error("could not connect to TWS: %r", exc)
            print(f"Could not connect: {exc}\nIs TWS or IB Gateway running with the API enabled "
                  f"on port {cfg.ibkr.port}? See README > Setup.", file=sys.stderr)
            return EXIT_NO_TWS
        if report is not None:
            print(f"Session over. Report: {report}")
        return 0
    if args.command == "history":
        return cmd_history(cfg, args)
    if args.command == "analyze":
        return cmd_analyze(cfg, args)
    if args.command == "test-order":
        return cmd_test_order(cfg, args.symbol)
    if args.command == "report":
        return cmd_report(cfg, args.day)
    if args.command == "backtest":
        return cmd_backtest(cfg, args)
    return 1


def cmd_history(cfg, args) -> int:
    from .broker import IBKRBroker
    from .history import download

    # Its own connection ID, so it can run next to the bot.
    cfg.ibkr.client_id += 1
    broker = IBKRBroker(cfg)
    try:
        broker.connect()
    except LiveAccountError as exc:
        print(f"Refusing to continue: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not connect: {exc}\nIs TWS running with the API enabled on port "
              f"{cfg.ibkr.port}?", file=sys.stderr)
        return EXIT_NO_TWS
    failed = []
    try:
        for symbol in [s.upper() for s in args.symbols] or cfg.stocks.symbols:
            print(f"{symbol}: downloading {args.months} months ...")
            try:
                got = download(broker, symbol, args.months, HISTORY_DIR, cfg.stocks.bar_seconds)
            except ConnectionError:
                raise
            except RuntimeError as exc:
                print(f"  {exc}", file=sys.stderr)
                got = None
            if got is None:
                failed.append(symbol)
    except ConnectionError as exc:
        print(f"Lost TWS ({exc}). Run the same command again; it continues where it stopped.",
              file=sys.stderr)
        return 1
    finally:
        broker.disconnect()
    if failed:
        print(f"No data for: {', '.join(failed)}", file=sys.stderr)
        return 1
    print(f"Saved in {HISTORY_DIR}. Next: tradebot analyze")
    return 0


def cmd_analyze(cfg, args) -> int:
    from .analyze import analyze
    from .history import load_history

    symbols = [s.upper() for s in args.symbols] or cfg.stocks.symbols
    bars = {s: load_history(s, HISTORY_DIR) for s in symbols}
    missing = [s for s, df in bars.items() if df is None]
    if missing:
        print(f"No history for {', '.join(missing)}. Run `tradebot history` first.", file=sys.stderr)
        return 1
    print("Testing ...")
    try:
        result = analyze(bars, cfg, fee=args.fee)
    except ValueError as exc:
        print(f"Can't analyze: {exc}", file=sys.stderr)
        return 1
    text = result.markdown()
    path = Path(cfg.engine.reports_dir) / f"analysis-{now_utc().date()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"(saved to {path})")
    return 0


def cmd_test_order(cfg, symbol: str | None) -> int:
    from .broker import IBKRBroker
    from .ordertest import run_test_order

    symbol = (symbol or cfg.stocks.symbols[0]).upper()
    broker = IBKRBroker(cfg)
    try:
        broker.connect()
    except LiveAccountError as exc:
        print(f"Refusing to continue: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not connect: {exc}\nIs TWS running with the API enabled on port "
              f"{cfg.ibkr.port}? If the bot is running, stop it first: both use the same "
              "connection ID.", file=sys.stderr)
        return EXIT_NO_TWS
    try:
        run_test_order(cfg, broker, Journal(cfg.engine.journal_path), symbol)
    except RuntimeError as exc:
        print(f"Test order failed: {exc}", file=sys.stderr)
        return 1
    finally:
        broker.disconnect()
    return 0


def cmd_check(cfg) -> int:
    from .broker import IBKRBroker

    broker = IBKRBroker(cfg)
    mode = "LIVE" if cfg.ibkr.allow_live else "paper"
    print(f"Connecting to IBKR at {cfg.ibkr.host}:{cfg.ibkr.port} ({mode}) ...")
    try:
        broker.connect()
    except OSError as exc:
        print(f"Could not connect: {exc}\nIs TWS or IB Gateway running with the API enabled "
              f"on port {cfg.ibkr.port}? See README > Setup.", file=sys.stderr)
        return 1
    except LiveAccountError as exc:
        print(f"Refusing to continue: {exc}", file=sys.stderr)
        return 1
    try:
        accounts = ", ".join(broker.account_ids())
        print(f"Account: {accounts} ({'LIVE allowed' if cfg.ibkr.allow_live else 'paper'})")
        print(f"Net liquidation: ${broker.net_liquidation():,.2f}")
        positions = broker.positions()
        print(f"Positions: {len(positions) or 'none'}")
        for p in positions.values():
            print(f"  {p.symbol:6} {p.market:6} qty={p.qty:g} avg_cost={p.avg_cost:.2f}")
        for market in ("stocks", "crypto"):
            m = cfg.market(market)
            if m.enabled:
                for symbol in m.symbols:
                    broker.contract(symbol, market)
                print(f"{market}: {', '.join(m.symbols)} (contracts OK)")
    finally:
        broker.disconnect()
    return 0


def cmd_report(cfg, day_str: str | None) -> int:
    from datetime import date

    from .report import write_report

    day = date.fromisoformat(day_str) if day_str else now_utc().date()
    path = write_report(Journal(cfg.engine.journal_path), day, cfg.engine.reports_dir)
    print(path.read_text())
    print(f"(saved to {path})")
    return 0


def cmd_backtest(cfg, args) -> int:
    from .backtest import load_csv, run_backtest

    if args.ibkr:
        from .broker import IBKRBroker

        broker = IBKRBroker(cfg)
        try:
            broker.connect()
        except LiveAccountError as exc:
            print(f"Refusing to continue: {exc}", file=sys.stderr)
            return 1
        try:
            bars = broker.bars(args.ibkr, args.market, duration=args.duration)
        finally:
            broker.disconnect()
        if bars.empty:
            print(f"IBKR returned no price data for {args.ibkr} ({args.market}). Check the "
                  "error above, usually a missing market data subscription.", file=sys.stderr)
            return 1
    elif args.csv:
        bars = load_csv(args.csv)
    else:
        print("give a CSV path or --ibkr SYMBOL", file=sys.stderr)
        return 2

    m = cfg.market(args.market)
    result = run_backtest(
        bars, cfg.strategy, cfg.risk, qty_decimals=m.qty_decimals,
        fee_per_order=args.fee, flatten_daily=args.market == "stocks",
        entry_hours=(
            (m.no_entry_minutes_after_open, m.no_entry_minutes_before_close)
            if args.market == "stocks" else None
        ),
        bar_seconds=m.bar_seconds,
    )
    for t in result.trades:
        print(f"{t.entry_time} -> {t.exit_time}  {t.entry:.2f} -> {t.exit:.2f}  "
              f"qty {t.qty:g}  P&L {t.pnl:+.2f}  ({t.reason})")
    print(result.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
