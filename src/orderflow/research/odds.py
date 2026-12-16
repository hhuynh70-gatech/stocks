"""Forward Long/Short excursion (MFE/MAE) & State-OrderFlow Odds engine."""

from __future__ import annotations

import numpy as np
import pandas as pd


def score_bucket_series(scores: pd.Series) -> pd.Series:
    """Bucket normalized Order Flow Scores (-100..+100) into interpretable regimes."""
    bins = [-100.01, -40.0, -10.0, 10.0, 40.0, 100.01]
    labels = [
        "1_strong_bear (-100..-40)",
        "2_mild_bear (-40..-10)",
        "3_neutral (-10..10)",
        "4_mild_bull (10..40)",
        "5_strong_bull (40..100)",
    ]
    return pd.cut(scores.astype(float), bins=bins, labels=labels).astype(str)


def attach_forward_outcomes(
    bars_df: pd.DataFrame,
    horizons_sec: list[int],
) -> pd.DataFrame:
    """Attach forward return, Long MFE/MAE, and Short MFE/MAE over future time horizons."""
    if bars_df.empty:
        return bars_df.copy()

    df = bars_df.sort_values("end_ns").reset_index(drop=True).copy()
    end_ns = df["end_ns"].astype(np.int64).to_numpy()
    close_px = df["close_price"].astype(float).to_numpy()
    high_px = df["high_price"].astype(float).to_numpy()
    low_px = df["low_price"].astype(float).to_numpy()
    n = len(df)

    for h_sec in horizons_sec:
        h_ns = int(h_sec) * 1_000_000_000
        fwd_ret = np.full(n, np.nan, dtype=float)
        long_mfe = np.full(n, np.nan, dtype=float)
        long_mae = np.full(n, np.nan, dtype=float)
        short_mfe = np.full(n, np.nan, dtype=float)
        short_mae = np.full(n, np.nan, dtype=float)

        for i in range(n - 1):
            entry = close_px[i]
            if entry <= 0:
                continue
            cutoff_ns = end_ns[i] + h_ns
            # Find last future bar starting/ending within cutoff
            j_end = int(np.searchsorted(end_ns, cutoff_ns, side="right"))
            if j_end <= i + 1:
                continue
            future_high = float(np.max(high_px[i + 1 : j_end]))
            future_low = float(np.min(low_px[i + 1 : j_end]))
            future_close = float(close_px[j_end - 1])

            fwd_ret[i] = ((future_close - entry) / entry) * 100.0
            long_mfe[i] = ((future_high - entry) / entry) * 100.0
            long_mae[i] = ((future_low - entry) / entry) * 100.0
            short_mfe[i] = ((entry - future_low) / entry) * 100.0
            short_mae[i] = ((entry - future_high) / entry) * 100.0

        df[f"fwd_ret_{h_sec}s"] = fwd_ret
        df[f"fwd_long_mfe_{h_sec}s"] = long_mfe
        df[f"fwd_long_mae_{h_sec}s"] = long_mae
        df[f"fwd_short_mfe_{h_sec}s"] = short_mfe
        df[f"fwd_short_mae_{h_sec}s"] = short_mae

    return df


def compute_odds_table(
    segments_df: pd.DataFrame,
    horizon_sec: int = 300,
    target_pct: float = 5.0,
    stop_pct: float = 3.0,
) -> pd.DataFrame:
    """Summarize Long vs Short win odds grouped by detector, state, and orderflow score bucket."""
    req_cols = [
        f"fwd_ret_{horizon_sec}s",
        f"fwd_long_mfe_{horizon_sec}s",
        f"fwd_long_mae_{horizon_sec}s",
        f"fwd_short_mfe_{horizon_sec}s",
        f"fwd_short_mae_{horizon_sec}s",
    ]
    if segments_df.empty or any(c not in segments_df.columns for c in req_cols):
        return pd.DataFrame()

    df = segments_df.dropna(subset=req_cols).copy()
    if df.empty:
        return pd.DataFrame()

    df["score_bucket"] = score_bucket_series(df["orderflow_score"])
    df["long_win"] = (
        (df[f"fwd_long_mfe_{horizon_sec}s"] >= target_pct)
        & (df[f"fwd_long_mae_{horizon_sec}s"] > -stop_pct)
    )
    df["short_win"] = (
        (df[f"fwd_short_mfe_{horizon_sec}s"] >= target_pct)
        & (df[f"fwd_short_mae_{horizon_sec}s"] > -stop_pct)
    )

    grouped = (
        df.groupby(["detector_id", "state_label", "score_bucket"], observed=True)
        .agg(
            samples=("bar_index", "count"),
            long_win_rate_pct=("long_win", lambda s: round(float(s.mean()) * 100.0, 2)),
            short_win_rate_pct=("short_win", lambda s: round(float(s.mean()) * 100.0, 2)),
            avg_fwd_ret_pct=(f"fwd_ret_{horizon_sec}s", lambda s: round(float(s.mean()), 2)),
            avg_long_mfe_pct=(f"fwd_long_mfe_{horizon_sec}s", lambda s: round(float(s.mean()), 2)),
            avg_long_mae_pct=(f"fwd_long_mae_{horizon_sec}s", lambda s: round(float(s.mean()), 2)),
            avg_short_mfe_pct=(f"fwd_short_mfe_{horizon_sec}s", lambda s: round(float(s.mean()), 2)),
            avg_short_mae_pct=(f"fwd_short_mae_{horizon_sec}s", lambda s: round(float(s.mean()), 2)),
            avg_orderflow_score=("orderflow_score", lambda s: round(float(s.mean()), 2)),
        )
        .reset_index()
        .sort_values(["detector_id", "long_win_rate_pct"], ascending=[True, False])
        .reset_index(drop=True)
    )
    return grouped
