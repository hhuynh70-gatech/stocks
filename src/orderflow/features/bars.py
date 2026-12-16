"""Bar builders converting nanosecond tbbo ticks into 10s, 1m, 5m, volume, and tick bars."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

_TF_RE = re.compile(r"^(\d+)(s|m|h)$", re.IGNORECASE)


def parse_timeframe_ns(timeframe: str) -> int:
    """Parse timeframe string like '10s', '1m', '5m' into nanoseconds."""
    match = _TF_RE.match(timeframe.strip())
    if not match:
        raise ValueError(f"Unsupported timeframe '{timeframe}'. Expected e.g. '10s', '1m', '5m'.")
    qty = int(match.group(1))
    unit = match.group(2).lower()
    mult = {"s": 1, "m": 60, "h": 3600}[unit]
    return qty * mult * 1_000_000_000


def _prepare_tick_primitives(ticks_df: pd.DataFrame) -> pd.DataFrame:
    """Precompute per-tick aggressor & sweep columns before bar aggregation."""
    df = ticks_df.sort_values("ts_event_ns").reset_index(drop=True).copy()
    side_col = "inferred_side" if "inferred_side" in df.columns else "side"
    side = df[side_col].astype(str).str.upper()

    is_buy = (side == "B").to_numpy()
    is_sell = (side == "A").to_numpy()
    size = df["size"].astype(np.int64).to_numpy()
    price = df["price"].astype(float).to_numpy()

    ask_sz = df["ask_sz"].astype(np.int64).to_numpy() if "ask_sz" in df.columns else np.zeros(len(df), dtype=np.int64)
    bid_sz = df["bid_sz"].astype(np.int64).to_numpy() if "bid_sz" in df.columns else np.zeros(len(df), dtype=np.int64)

    df["_buy_vol"] = np.where(is_buy, size, 0)
    df["_sell_vol"] = np.where(is_sell, size, 0)
    df["_buy_trades"] = is_buy.astype(np.int64)
    df["_sell_trades"] = is_sell.astype(np.int64)
    df["_buy_sweep_vol"] = np.where(is_buy & (ask_sz > 0) & (size >= ask_sz), size, 0)
    df["_sell_sweep_vol"] = np.where(is_sell & (bid_sz > 0) & (size >= bid_sz), size, 0)
    df["_dollar_vol"] = price * size
    if "spread_bps" not in df.columns:
        df["spread_bps"] = 0.0
    return df


def _aggregate_grouped_ticks(
    df: pd.DataFrame,
    group_key: pd.Series,
    bar_kind: str,
) -> pd.DataFrame:
    """Shared bar aggregator across time, volume, and tick bars."""
    if df.empty:
        return pd.DataFrame()

    grouped = df.groupby(group_key, sort=True)
    agg = grouped.agg(
        start_ns=("ts_event_ns", "min"),
        end_ns=("ts_event_ns", "max"),
        open_price=("price", "first"),
        high_price=("price", "max"),
        low_price=("price", "min"),
        close_price=("price", "last"),
        volume=("size", "sum"),
        buy_volume=("_buy_vol", "sum"),
        sell_volume=("_sell_vol", "sum"),
        buy_trades=("_buy_trades", "sum"),
        sell_trades=("_sell_trades", "sum"),
        buy_sweep_vol=("_buy_sweep_vol", "sum"),
        sell_sweep_vol=("_sell_sweep_vol", "sum"),
        dollar_vol=("_dollar_vol", "sum"),
        trade_count=("price", "count"),
        avg_spread_bps=("spread_bps", "mean"),
    ).reset_index(drop=True)

    agg["bar_index"] = np.arange(len(agg), dtype=np.int64)
    agg["bar_kind"] = bar_kind
    agg["vwap"] = np.where(agg["volume"] > 0, agg["dollar_vol"] / agg["volume"], agg["close_price"])
    agg["duration_sec"] = np.maximum((agg["end_ns"] - agg["start_ns"]) / 1e9, 0.001)
    return agg.drop(columns=["dollar_vol"])


def build_time_bars(ticks_df: pd.DataFrame, timeframe: str = "1m") -> pd.DataFrame:
    """Aggregate nanosecond tbbo ticks into fixed-interval time bars (e.g., 10s, 1m, 5m)."""
    if ticks_df.empty:
        return pd.DataFrame()
    tf_ns = parse_timeframe_ns(timeframe)
    df = _prepare_tick_primitives(ticks_df)
    buckets = (df["ts_event_ns"] // tf_ns) * tf_ns
    bars = _aggregate_grouped_ticks(df, buckets, bar_kind=timeframe)
    # Snap start_ns / end_ns to clean bucket boundaries while keeping exact ordering
    bucket_vals = np.sort(buckets.unique())
    bars["start_ns"] = bucket_vals
    bars["end_ns"] = bucket_vals + tf_ns - 1
    bars["duration_sec"] = tf_ns / 1e9
    return bars


def build_volume_bars(ticks_df: pd.DataFrame, shares_per_bar: int = 25_000) -> pd.DataFrame:
    """Aggregate nanosecond ticks into bars each time `shares_per_bar` shares trade."""
    if ticks_df.empty:
        return pd.DataFrame()
    if shares_per_bar <= 0:
        raise ValueError("shares_per_bar must be positive.")
    df = _prepare_tick_primitives(ticks_df)
    cum_vol = df["size"].cumsum() - 1
    buckets = cum_vol // int(shares_per_bar)
    return _aggregate_grouped_ticks(df, buckets, bar_kind=f"vol_{shares_per_bar}")


def build_tick_bars(ticks_df: pd.DataFrame, trades_per_bar: int = 250) -> pd.DataFrame:
    """Aggregate nanosecond ticks into bars every `trades_per_bar` executions."""
    if ticks_df.empty:
        return pd.DataFrame()
    if trades_per_bar <= 0:
        raise ValueError("trades_per_bar must be positive.")
    df = _prepare_tick_primitives(ticks_df)
    buckets = pd.Series(np.arange(len(df), dtype=np.int64) // int(trades_per_bar), index=df.index)
    return _aggregate_grouped_ticks(df, buckets, bar_kind=f"tick_{trades_per_bar}")


def build_all_bar_sets(
    ticks_df: pd.DataFrame,
    timeframes: list[str],
    volume_bar_shares: int,
    tick_bar_trades: int,
) -> dict[str, pd.DataFrame]:
    """Build all configured timeframe, volume, and tick bar tables from one tick DataFrame."""
    result: dict[str, pd.DataFrame] = {}
    for tf in timeframes:
        result[tf] = build_time_bars(ticks_df, tf)
    result[f"vol_{volume_bar_shares}"] = build_volume_bars(ticks_df, volume_bar_shares)
    result[f"tick_{tick_bar_trades}"] = build_tick_bars(ticks_df, tick_bar_trades)
    return result
