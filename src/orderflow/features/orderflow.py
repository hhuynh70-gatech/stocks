"""Order flow metrics and normalized composite Order Flow Score (-100 to +100)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from orderflow.config import OrderFlowScoreWeights


def compute_orderflow_features(
    bars_df: pd.DataFrame,
    weights: OrderFlowScoreWeights | None = None,
) -> pd.DataFrame:
    """Compute CVD, delta ratio, aggression/sweep imbalances, velocity, and OrderFlow Score."""
    if bars_df.empty:
        return bars_df.copy()

    w = weights or OrderFlowScoreWeights()
    df = bars_df.sort_values("bar_index").reset_index(drop=True).copy()

    vol = df["volume"].astype(float).to_numpy()
    buy_vol = df["buy_volume"].astype(float).to_numpy()
    sell_vol = df["sell_volume"].astype(float).to_numpy()
    trades = df["trade_count"].astype(float).to_numpy()
    buy_trades = df["buy_trades"].astype(float).to_numpy()
    sell_trades = df["sell_trades"].astype(float).to_numpy()
    buy_sweep = df["buy_sweep_vol"].astype(float).to_numpy()
    sell_sweep = df["sell_sweep_vol"].astype(float).to_numpy()
    duration = np.maximum(df["duration_sec"].astype(float).to_numpy(), 0.001)

    delta = buy_vol - sell_vol
    cvd = np.cumsum(delta)

    delta_ratio = np.divide(delta, vol, out=np.zeros_like(vol, dtype=float), where=vol > 0)
    aggression_imbalance = np.divide(
        buy_trades - sell_trades,
        trades,
        out=np.zeros_like(trades, dtype=float),
        where=trades > 0,
    )

    sweep_total = buy_sweep + sell_sweep
    sweep_imbalance = np.divide(
        buy_sweep - sell_sweep,
        sweep_total,
        out=np.zeros_like(sweep_total, dtype=float),
        where=sweep_total > 0,
    )

    # CVD slope normalized by rolling volume so score stays comparable across float/price tiers
    cvd_s = pd.Series(cvd)
    vol_roll = pd.Series(vol).rolling(10, min_periods=1).mean().clip(lower=1.0)
    cvd_diff = cvd_s.diff(periods=3).fillna(cvd_s)
    cvd_slope_norm = np.tanh((cvd_diff / (3.0 * vol_roll)).to_numpy())

    trade_velocity = trades / duration
    vel_s = pd.Series(trade_velocity)
    vel_mean = vel_s.rolling(20, min_periods=1).mean()
    vel_std = vel_s.rolling(20, min_periods=2).std().fillna(1.0).clip(lower=1e-6)
    vel_z = ((vel_s - vel_mean) / vel_std).fillna(0.0).to_numpy()
    # Only amplify velocity when tape is faster than recent average (vel_z > 0)
    signed_vel_norm = np.tanh(np.maximum(vel_z, 0.0) / 2.0) * np.sign(delta_ratio)

    weight_sum = (
        w.delta_ratio
        + w.cvd_slope
        + w.aggression_imbalance
        + w.sweep_imbalance
        + w.velocity_zscore
    )
    norm_factor = 1.0 / weight_sum if weight_sum > 0 else 1.0

    raw_composite = (
        w.delta_ratio * delta_ratio
        + w.cvd_slope * cvd_slope_norm
        + w.aggression_imbalance * aggression_imbalance
        + w.sweep_imbalance * sweep_imbalance
        + w.velocity_zscore * signed_vel_norm
    ) * norm_factor

    orderflow_score = np.clip(raw_composite * 100.0, -100.0, 100.0)

    df["delta"] = delta
    df["cvd"] = cvd
    df["delta_ratio"] = delta_ratio
    df["cvd_slope_norm"] = cvd_slope_norm
    df["aggression_imbalance"] = aggression_imbalance
    df["sweep_imbalance"] = sweep_imbalance
    df["trade_velocity"] = trade_velocity
    df["orderflow_score"] = np.round(orderflow_score, 2)

    # Bar return, range & directional tape speed/trend/absorption features for HMM & rules
    prev_close = df["close_price"].shift(1).fillna(df["open_price"])
    return_pct = np.where(
        prev_close > 0, ((df["close_price"] - prev_close) / prev_close) * 100.0, 0.0
    )
    df["return_pct"] = return_pct
    df["range_pct"] = np.where(
        df["low_price"] > 0,
        ((df["high_price"] - df["low_price"]) / df["low_price"]) * 100.0,
        0.0,
    )
    df["log_volume"] = np.log1p(np.maximum(vol, 0.0))

    log_vel = np.log1p(np.maximum(trade_velocity, 0.0))
    log_vel_base = pd.Series(log_vel).rolling(30, min_periods=1).mean().clip(lower=1e-6).to_numpy()
    speed_rel = log_vel / log_vel_base
    signed_tape_speed = np.tanh((speed_rel - 0.5) * delta_ratio * 2.0)
    tape_accel = pd.Series(signed_tape_speed).diff(3).fillna(0.0).to_numpy()

    flow_trend = pd.Series(orderflow_score / 100.0).ewm(span=5, adjust=False).mean().to_numpy()
    ema5 = df["close_price"].astype(float).ewm(span=5, adjust=False).mean()
    ema5_prev = ema5.shift(3).fillna(ema5.iloc[0])
    price_trend_pct = np.where(ema5_prev > 0, ((ema5 - ema5_prev) / ema5_prev) * 100.0, 0.0)
    effort_vs_result = np.tanh(delta_ratio - np.tanh(return_pct / 1.5))

    df["speed_rel"] = np.round(speed_rel, 4)
    df["signed_tape_speed"] = np.round(signed_tape_speed, 4)
    df["tape_acceleration"] = np.round(tape_accel, 4)
    df["flow_trend"] = np.round(flow_trend, 4)
    df["price_trend_pct"] = np.round(price_trend_pct, 4)
    df["effort_vs_result"] = np.round(effort_vs_result, 4)
    return df
