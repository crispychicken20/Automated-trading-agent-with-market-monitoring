"""`tradebot analyze`: does any version of the strategy make money, after costs?

Trying many settings and keeping the best always finds something that looks good by luck. So
the settings are chosen on the older two thirds of the data only, and the choice is judged
once on the newest third, which played no part in choosing it.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from datetime import date
from itertools import product

import numpy as np
import pandas as pd

from .config import Config, StrategyConfig
from .hours import ET, stock_entry_allowed
from .journal import business_days_ago
from .risk import AccountState, RiskManager
from .strategy import add_indicators

TRAIN_SHARE = 2 / 3
MIN_TRADES = 30     # fewer trades than this prove nothing either way
MIN_T = 2.0         # average trade must be this many standard errors above zero


@dataclass(frozen=True)
class Variant:
    kind: str                 # "trend" (the live strategy), "breakout" or "dip"
    params: tuple             # see entries_exits
    stop: float
    take: float

    def __str__(self) -> str:
        if self.kind == "trend":
            rule = "EMA {}/{} crossover, volume {}x".format(*self.params)
        elif self.kind == "breakout":
            rule = "breakout above the last {} bars, volume {}x".format(*self.params)
        else:
            rule = "buy the dip, RSI back above {}".format(*self.params)
        return f"{rule}, stop {self.stop:g}%, target {self.take:g}%"


@dataclass(frozen=True)
class SimTrade:
    symbol: str
    day: date
    pnl: float     # after slippage and fees
    gross: float   # before them


def live_variant(cfg: Config) -> Variant:
    s, r = cfg.strategy, cfg.risk
    return Variant("trend", (s.fast_ema, s.slow_ema, s.volume_multiplier),
                   r.stop_loss_pct, r.take_profit_pct)


def variants(cfg: Config) -> list[Variant]:
    exits = [(1.0, 2.0), (1.5, 3.0), (3.0, 6.0)]
    rules = (
        [("trend", (f, s, v)) for (f, s), v in product([(5, 20), (9, 21), (20, 50)], [1.0, 1.5, 2.5])]
        + [("breakout", p) for p in product([39, 78], [1.0, 1.5])]
        + [("dip", (r,)) for r in (25, 30)]
    )
    found = [Variant(k, p, stop, take) for (k, p), (stop, take) in product(rules, exits)]
    live = live_variant(cfg)
    return [live] + [v for v in found if v != live]


def entries_exits(df: pd.DataFrame, v: Variant, strat: StrategyConfig):
    """Per bar: whether the rule wants to buy, and whether it wants out of a position."""
    n = np.arange(len(df))
    if v.kind == "trend":
        fast, slow, mult = v.params
        s = dataclasses.replace(strat, fast_ema=fast, slow_ema=slow, volume_multiplier=mult)
        d = add_indicators(df, s)
        above = d["ema_fast"] > d["ema_slow"]
        crossed = above & (d["ema_fast"].shift(1) <= d["ema_slow"].shift(1))
        buy = (crossed & (d["volume"] >= mult * d["vol_avg"]) & (d["rsi"] <= s.rsi_max_entry)
               & (n >= max(slow, s.volume_lookback) + 1))
        return buy.to_numpy(), (d["ema_fast"] < d["ema_slow"]).to_numpy()
    d = add_indicators(df, strat)
    if v.kind == "breakout":
        lookback, mult = v.params
        high = d["high"].shift(1).rolling(lookback).max()
        buy = (d["close"] > high) & (d["volume"] >= mult * d["vol_avg"])
        return buy.to_numpy(), (d["close"] < d["ema_slow"]).to_numpy()
    level, = v.params
    buy = (d["rsi"] > level) & (d["rsi"].shift(1) <= level) & (n > strat.rsi_period * 3)
    return buy.to_numpy(), (d["rsi"] > 55).to_numpy()


class Market:
    """Every symbol's bars on one shared time axis, with what doesn't depend on the variant."""

    def __init__(self, bars: dict[str, pd.DataFrame], cfg: Config):
        m = cfg.stocks
        self.symbols = list(bars)
        start = max(df["date"].iloc[0] for df in bars.values())
        self.bars = {s: df[df["date"] >= start].reset_index(drop=True) for s, df in bars.items()}
        times = pd.DatetimeIndex(sorted(set().union(*(df["date"] for df in self.bars.values()))))
        self.at = {s: times.get_indexer(df["date"]) for s, df in self.bars.items()}
        self.days = [t.date() for t in times.tz_convert(ET)]
        length = pd.Timedelta(seconds=m.bar_seconds)
        self.open_ok = np.array([
            stock_entry_allowed((t + length).to_pydatetime(), m.no_entry_minutes_after_open,
                                m.no_entry_minutes_before_close)
            for t in times
        ])
        self.close = self.grid({s: df["close"].to_numpy(float) for s, df in self.bars.items()}, np.nan)
        lasts = {}
        for s, df in self.bars.items():
            day = df["date"].dt.tz_convert(ET).dt.date
            lasts[s] = (day != day.shift(-1)).to_numpy()
        self.last_of_day = self.grid(lasts, False)

    def grid(self, columns: dict[str, np.ndarray], fill) -> np.ndarray:
        out = np.full((len(self.days), len(self.symbols)), fill)
        for j, s in enumerate(self.symbols):
            out[self.at[s], j] = columns[s]
        return out


def simulate(market: Market, v: Variant, cfg: Config, fee: float) -> list[SimTrade]:
    """All symbols together, under the live risk limits, with the fills `backtest` uses."""
    signals = {s: entries_exits(df, v, cfg.strategy) for s, df in market.bars.items()}
    buy = market.grid({s: x[0] for s, x in signals.items()}, False)
    out = market.grid({s: x[1] for s, x in signals.items()}, False)
    buy &= market.open_ok[:, None] & ~market.last_of_day
    risk = RiskManager(cfg.risk)
    trades: list[SimTrade] = []
    pos: dict[int, tuple[float, float, float]] = {}  # column -> (entry price, raw price, qty)
    busy = buy.any(axis=1)

    for i in range(len(market.days)):
        if not pos and not busy[i]:
            continue
        day, sold = market.days[i], set()
        for j, (entry, raw, qty) in list(pos.items()):
            price = market.close[i, j]
            if math.isnan(price):
                continue
            change = (price / entry - 1) * 100
            if change <= -v.stop or change >= v.take or out[i, j] or market.last_of_day[i, j]:
                pnl = (risk.limit_price("SELL", price) - entry) * qty - 2 * fee
                trades.append(SimTrade(market.symbols[j], day, pnl, (price - raw) * qty))
                del pos[j]
                sold.add(j)
        for j in np.flatnonzero(buy[i]):
            if j in pos or j in sold:
                continue
            week = business_days_ago(day, 4)
            recent = [t for t in trades[-50:] if t.day >= week]
            today = [t for t in recent if t.day == day]
            committed = sum(e * q for e, _, q in pos.values())
            ok, _ = risk.can_open(AccountState(
                open_positions=len(pos), trades_today=2 * len(today) + len(pos),
                daily_pnl=sum(t.pnl for t in today),
                stock_day_trades_5d=len(recent), committed_usd=committed,
            ), "stocks")
            price = float(market.close[i, j])
            entry = risk.limit_price("BUY", price)
            qty = risk.position_size(entry, 0, committed) if ok else 0
            if qty > 0:
                pos[j] = (entry, price, qty)
    return trades


@dataclass
class Score:
    trades: int
    net: float
    gross: float
    wins: float
    t: float  # average trade divided by its standard error

    @classmethod
    def of(cls, trades: list[SimTrade]) -> Score:
        p = np.array([t.pnl for t in trades])
        if not len(p):
            return cls(0, 0.0, 0.0, 0.0, 0.0)
        sd = p.std(ddof=1) if len(p) > 1 else 0.0
        t = float(p.mean() / (sd / math.sqrt(len(p)))) if sd else 0.0
        return cls(len(p), float(p.sum()), sum(x.gross for x in trades), float((p > 0).mean()), t)

    @property
    def proven(self) -> bool:
        return self.trades >= MIN_TRADES and self.net > 0 and self.t >= MIN_T


@dataclass
class Analysis:
    symbols: list[str]
    first: date
    split: date
    last: date
    tried: int
    profitable_in_training: int
    live: Variant
    best: Variant | None
    train: dict[Variant, Score]
    test: dict[Variant, Score]
    live_by_symbol: dict[str, Score]
    hold_test: float
    hold_usd: float

    @property
    def cost_per_trade(self) -> float:
        a, b = self.train[self.live], self.test[self.live]
        n = a.trades + b.trades
        return (a.gross + b.gross - a.net - b.net) / n if n else 0.0

    def verdict(self) -> str:
        if self.best is None:
            return (f"**No edge.** No version made money over {MIN_TRADES} or more trades, even on "
                    "the older data used for choosing. Don't use real money.")
        s = self.test[self.best]
        if s.proven:
            text = ("**Promising, not proven.** The chosen version also made money on data it had "
                    "never seen, by more than luck easily explains. Next step: paper trade it for "
                    "a few months before considering real money.")
            if s.net < self.hold_test:
                text += " Simply holding the stocks still made more over the same period."
            return text
        if s.net > 0:
            return ("**No reliable edge.** The chosen version was up on the unseen data, but by so "
                    "little, or over so few trades, that luck explains it. Don't use real money.")
        return ("**No edge.** The version that looked best on the older data lost money on the "
                "newer data it had never seen. Don't use real money.")

    def markdown(self) -> str:
        def row(name: str, s: Score) -> str:
            return (f"| {name} | {s.trades} | {s.wins:.0%} | ${s.gross:+,.2f} | "
                    f"${s.net:+,.2f} | {s.t:+.1f} |")

        head = ["| | Trades | Won | Before costs | After costs | Luck test |",
                "|---|---|---|---|---|---|"]
        lines = [
            f"# Strategy analysis: {', '.join(self.symbols)}", "", self.verdict(), "",
            f"- Data: {self.first} to {self.last}. Settings chosen on data before {self.split}, "
            "judged on data from then on.",
            f"- {self.tried} versions tried; {self.profitable_in_training} made money after costs "
            "on the older data.",
            f"- Luck test: {MIN_T:g} or more, with at least {MIN_TRADES} trades, is hard to get by "
            "chance. Near 0 is noise, negative is losing.",
            f"- Slippage and fees cost the current settings ${self.cost_per_trade:,.2f} per trade "
            "(buy and sell).",
            "", "## Newer data (the result that counts)", "", *head,
            row("Current settings", self.test[self.live]),
        ]
        if self.best and self.best != self.live:
            lines.append(row("Best version from older data", self.test[self.best]))
        lines += [
            "", f"Buying and holding the same stocks with ${self.hold_usd:,.0f} over this period: "
            f"${self.hold_test:+,.2f} (before dividends).",
            "", "## Older data (used for choosing, so flattering)", "", *head,
            row("Current settings", self.train[self.live]),
        ]
        ranked = sorted((v for v in self.train if v != self.live and self.train[v].trades),
                        key=lambda v: self.train[v].net, reverse=True)
        lines += [row(str(v), self.train[v]) for v in ranked[:5]]
        lines += ["", "## Current settings by stock (all data)", "", *head]
        lines += [row(s, x) for s, x in self.live_by_symbol.items()]
        lines += [
            "", "Current settings: " + str(self.live) + ".",
            "Best version: " + (str(self.best) if self.best else "none") + ".", "",
            "Past results don't guarantee future ones. Each time settings are changed after "
            "looking at the newer data, that data becomes less of a fair test.",
        ]
        return "\n".join(lines) + "\n"


def analyze(bars: dict[str, pd.DataFrame], cfg: Config, fee: float = 1.0,
            candidates: list[Variant] | None = None) -> Analysis:
    market = Market(bars, cfg)
    days = sorted(set(market.days))
    if len(days) < 30:
        raise ValueError(f"only {len(days)} trading days shared by all symbols; download more")
    split = days[int(len(days) * TRAIN_SHARE)]
    train, test, runs = {}, {}, {}
    live = live_variant(cfg)
    candidates = candidates or variants(cfg)
    for v in candidates:
        runs[v] = simulate(market, v, cfg, fee)
        train[v] = Score.of([t for t in runs[v] if t.day < split])
        test[v] = Score.of([t for t in runs[v] if t.day >= split])
    eligible = [v for v in candidates if train[v].trades >= MIN_TRADES and train[v].net > 0]
    best = max(eligible, key=lambda v: train[v].net, default=None)

    usd = cfg.risk.max_total_budget_usd
    hold = 0.0
    for df in market.bars.values():
        part = df.loc[df["date"].dt.tz_convert(ET).dt.date >= split, "close"]
        hold += usd / len(market.bars) * (part.iloc[-1] / part.iloc[0] - 1) if len(part) else 0.0
    return Analysis(
        market.symbols, days[0], split, days[-1], len(candidates),
        sum(s.net > 0 for s in train.values()), live, best, train, test,
        {s: Score.of([t for t in runs[live] if t.symbol == s]) for s in market.symbols},
        hold, usd,
    )
