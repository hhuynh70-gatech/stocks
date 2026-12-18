"""Forward Long/Short excursion (MFE/MAE) & State-OrderFlow Odds engine."""

from __future__ import annotations

from collections import deque

import numpy as np
import pandas as pd

SCORE_BUCKET_LABELS = [
    "Strong Bear (-100 to -40)",
    "Mild Bear (-40 to -10)",
    "Neutral (-10 to +10)",
    "Mild Bull (+10 to +40)",
    "Strong Bull (+40 to +100)",
]


def score_bucket_series(scores: pd.Series) -> pd.Series:
    """Bucket normalized Order Flow Scores (-100..+100) into ordered readable regimes."""
    bins = [-100.01, -40.0, -10.0, 10.0, 40.0, 100.01]
    return pd.cut(scores.astype(float), bins=bins, labels=SCORE_BUCKET_LABELS)


def attach_forward_outcomes(
    bars_df: pd.DataFrame,
    horizons_sec: list[int],
) -> pd.DataFrame:
    """Attach forward return, Long MFE/MAE, and Short MFE/MAE in O(N) time per horizon."""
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

        # Sliding window [i + 1, j_end) with monotonic deques for O(N) max(high) & min(low)
        max_dq: deque[int] = deque()
        min_dq: deque[int] = deque()
        j_end = 1

        for i in range(n - 1):
            cutoff_ns = end_ns[i] + h_ns
            while j_end < n and end_ns[j_end] <= cutoff_ns:
                hi_val = high_px[j_end]
                while max_dq and high_px[max_dq[-1]] <= hi_val:
                    max_dq.pop()
                max_dq.append(j_end)

                lo_val = low_px[j_end]
                while min_dq and low_px[min_dq[-1]] >= lo_val:
                    min_dq.pop()
                min_dq.append(j_end)

                j_end += 1

            while max_dq and max_dq[0] <= i:
                max_dq.popleft()
            while min_dq and min_dq[0] <= i:
                min_dq.popleft()

            entry = close_px[i]
            if entry <= 0 or j_end <= i + 1 or not max_dq or not min_dq:
                continue

            future_high = float(high_px[max_dq[0]])
            future_low = float(low_px[min_dq[0]])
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
