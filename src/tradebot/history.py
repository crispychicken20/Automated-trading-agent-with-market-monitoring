"""`tradebot history`: download months of bars from IBKR into data/history/ for `analyze`."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

import pandas as pd

from .engine import STOCK_DATA_DELAY, completed_bars

CHUNK_DAYS = 30


class HistorySource(Protocol):
    def bars(self, symbol: str, market: str, duration: str | None = None,
             end: datetime | None = None) -> pd.DataFrame: ...
    def sleep(self, seconds: float) -> None: ...


def history_path(symbol: str, folder: str | Path) -> Path:
    return Path(folder) / f"{symbol}.csv"


def load_history(symbol: str, folder: str | Path) -> pd.DataFrame | None:
    path = history_path(symbol, folder)
    if not path.exists():
        return None
    df = pd.read_csv(path)
    df["date"] = pd.to_datetime(df["date"], utc=True)
    return df


def merge(*frames: pd.DataFrame | None) -> pd.DataFrame:
    df = pd.concat([f for f in frames if f is not None and not f.empty])
    return df.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)


def download(
    source: HistorySource, symbol: str, months: int, folder: str | Path, bar_seconds: int,
    now: datetime | None = None, say: Callable[[str], None] = print, pause: float = 2.0,
) -> pd.DataFrame | None:
    """Walk back from now in 30-day requests, skipping what is already on disk.

    Saves after each request, but only once the new bars join up with the saved ones, so an
    interrupted run never leaves a hole in the file.
    """
    now = now or datetime.now(timezone.utc)
    target = pd.Timestamp(now) - pd.DateOffset(months=months)
    saved = load_history(symbol, folder)
    fresh: pd.DataFrame | None = None
    end = pd.Timestamp(now)
    path = history_path(symbol, folder)
    path.parent.mkdir(parents=True, exist_ok=True)

    while end > target:
        chunk = pd.DataFrame()
        for _ in range(2):  # an empty answer can be a timeout, so ask twice
            chunk = source.bars(symbol, "stocks", duration=f"{CHUNK_DAYS} D",
                                end=end.to_pydatetime())
            if not chunk.empty:
                break
            source.sleep(pause)
        if chunk.empty:
            say(f"  {symbol}: IBKR has nothing before {end:%Y-%m-%d}")
            break
        chunk["date"] = pd.to_datetime(chunk["date"], utc=True)
        # The newest bar may still be filling, more so in a delayed feed.
        chunk = completed_bars(chunk, now - STOCK_DATA_DELAY, bar_seconds)
        fresh = merge(fresh, chunk)
        oldest = fresh["date"].iloc[0]
        if saved is not None and oldest <= saved["date"].iloc[-1]:
            fresh, saved = merge(saved, fresh), None
            oldest = fresh["date"].iloc[0]
        if saved is None:
            fresh.to_csv(path, index=False)
        say(f"  {symbol}: back to {oldest:%Y-%m-%d} ({len(fresh):,} bars)")
        if oldest >= end:
            break
        end = oldest
        source.sleep(pause)
    return load_history(symbol, folder)
