from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from orderflow.features.bars import build_tick_bars, build_time_bars, build_volume_bars
from orderflow.features.orderflow import compute_orderflow_features


def _synthetic_ticks(n: int = 120) -> pd.DataFrame:
    base_ns = 1_765_377_000_000_000_000  # 2025-12-10 epoch ns
    ts = base_ns + np.arange(n, dtype=np.int64) * 500_000_000  # 0.5s apart -> 60s span
    sides = np.where(np.arange(n) < 80, "B", "A")
    prices = 5.0 + np.cumsum(np.where(sides == "B", 0.01, -0.015))
    sizes = np.full(n, 200, dtype=np.int64)
    return pd.DataFrame(
        {
            "ts_event_ns": ts,
            "symbol": "ABCD",
            "price": prices,
            "size": sizes,
            "side": sides,
            "inferred_side": sides,
            "bid_px": prices - 0.01,
            "ask_px": prices + 0.01,
            "bid_sz": np.full(n, 150, dtype=np.int64),
            "ask_sz": np.full(n, 150, dtype=np.int64),
            "spread_bps": np.full(n, 40.0),
        }
    )


class TestBarsAndOrderFlow(unittest.TestCase):
    def test_10s_1m_volume_and_tick_bars(self) -> None:
        ticks = _synthetic_ticks(120)
        bars_10s = build_time_bars(ticks, "10s")
        bars_1m = build_time_bars(ticks, "1m")
        bars_vol = build_volume_bars(ticks, shares_per_bar=4000)
        bars_tick = build_tick_bars(ticks, trades_per_bar=30)

        self.assertGreaterEqual(len(bars_10s), 6)
        self.assertGreaterEqual(len(bars_1m), 1)
        self.assertEqual(len(bars_vol), 6)  # 120 * 200 = 24,000 shares / 4,000 = 6
        self.assertEqual(len(bars_tick), 4)  # 120 / 30 = 4
        self.assertEqual(int(bars_10s["volume"].sum()), 24_000)

    def test_orderflow_score_signs_and_bounds(self) -> None:
        ticks = _synthetic_ticks(120)
        bars_10s = build_time_bars(ticks, "10s")
        scored = compute_orderflow_features(bars_10s)

        self.assertTrue((scored["orderflow_score"] >= -100.0).all())
        self.assertTrue((scored["orderflow_score"] <= 100.0).all())
        # Early bars are all buy sweeps -> strongly positive; late bars all sell -> negative
        self.assertGreater(scored["orderflow_score"].iloc[1], 50.0)
        self.assertLess(scored["orderflow_score"].iloc[-1], -20.0)


if __name__ == "__main__":
    unittest.main()
