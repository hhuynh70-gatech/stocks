"""Rule-based market state detector (uptrending, downtrending, consolidating, extensible)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from orderflow.config import RuleStatesConfig
from orderflow.states.base import StateDetector


class RuleStateDetector(StateDetector):
    """Classifies bars into `uptrending`, `downtrending`, `consolidating`, or `parabolic_spike`."""

    detector_type = "rule"

    def __init__(self, config: RuleStatesConfig | None = None, include_parabolic: bool = False) -> None:
        self.config = config or RuleStatesConfig()
        self.include_parabolic = include_parabolic

    def detect(
        self,
        bars_df: pd.DataFrame,
        symbol: str,
        trade_date: str,
        bar_kind: str,
    ) -> pd.DataFrame:
        if bars_df.empty:
            return bars_df.copy()

        df = bars_df.sort_values("bar_index").reset_index(drop=True).copy()
        cfg = self.config

        close = df["close_price"].astype(float)
        ema_fast = close.ewm(span=max(1, cfg.ema_fast), adjust=False).mean()
        ema_slow = close.ewm(span=max(2, cfg.ema_slow), adjust=False).mean()

        # Slope of fast EMA over 3 bars relative to price
        ema_prev = ema_fast.shift(3).fillna(ema_fast.iloc[0])
        slope_pct = np.where(ema_prev > 0, ((ema_fast - ema_prev) / ema_prev) * 100.0, 0.0)

        # Rolling price compression range over slow window
        roll_high = df["high_price"].rolling(cfg.ema_fast, min_periods=1).max()
        roll_low = df["low_price"].rolling(cfg.ema_fast, min_periods=1).min()
        roll_range_pct = np.where(roll_low > 0, ((roll_high - roll_low) / roll_low) * 100.0, 0.0)

        labels = np.full(len(df), "consolidating", dtype=object)

        uptrend_mask = (slope_pct >= cfg.uptrend_min_slope_pct) & (ema_fast >= ema_slow)
        downtrend_mask = (slope_pct <= cfg.downtrend_max_slope_pct) & (ema_fast <= ema_slow)
        tight_range_mask = roll_range_pct <= cfg.consolidation_max_range_pct

        # Trend takes precedence unless range is tightly compressed without clear EMA separation
        labels[uptrend_mask] = "uptrending"
        labels[downtrend_mask] = "downtrending"
        labels[tight_range_mask & ~uptrend_mask & ~downtrend_mask] = "consolidating"

        if self.include_parabolic and "return_pct" in df.columns:
            parabolic_mask = df["return_pct"].to_numpy() >= cfg.parabolic_min_bar_gain_pct
            labels[parabolic_mask] = "parabolic_spike"

        df["symbol"] = symbol.upper()
        df["trade_date"] = trade_date
        df["detector_id"] = f"rule_{bar_kind}"
        df["state_label"] = labels
        df["ema_fast"] = ema_fast
        df["ema_slow"] = ema_slow
        df["ema_slope_pct"] = np.round(slope_pct, 4)
        return df
