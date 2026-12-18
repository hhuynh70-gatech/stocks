from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from tv_charts import (  # noqa: E402
    prepare_daily_tv_payload,
    prepare_intraday_tv_payload,
    render_daily_tv_html,
    render_intraday_tv_html,
)


class TestTradingViewCharts(unittest.TestCase):
    def test_intraday_payload_deduplicates_timestamps_and_includes_volume_and_flow(self) -> None:
        base_ns = 1_765_800_000_000_000_000
        df = pd.DataFrame(
            [
                {
                    "start_ns": base_ns,
                    "open_price": 2.0,
                    "high_price": 2.2,
                    "low_price": 1.9,
                    "close_price": 2.1,
                    "volume": 5000,
                    "buy_volume": 3500,
                    "sell_volume": 1500,
                    "trade_count": 40,
                    "orderflow_score": 45.0,
                    "cvd": 2000.0,
                    "state_label": "uptrending",
                },
                {
                    # Same second (like fast volume/tick bars) must become strictly ascending
                    "start_ns": base_ns + 200_000_000,
                    "open_price": 2.1,
                    "high_price": 2.3,
                    "low_price": 2.05,
                    "close_price": 2.25,
                    "volume": 8000,
                    "buy_volume": 3000,
                    "sell_volume": 5000,
                    "trade_count": 65,
                    "orderflow_score": -20.0,
                    "cvd": 0.0,
                    "state_label": "consolidating",
                },
            ]
        )
        payload = prepare_intraday_tv_payload(df)
        times = [c["time"] for c in payload["candles"]]
        self.assertEqual(len(times), 2)
        self.assertGreater(times[1], times[0])
        self.assertEqual(payload["volumes"][0]["value"], 5000)
        self.assertEqual(payload["ofScores"][0]["value"], 45.0)

        html = render_intraday_tv_html(df, "TEST 10s")
        self.assertIn("LightweightCharts.createChart", html)
        self.assertIn("CandlestickSeries", html)
        self.assertIn("subscribeCrosshairMove", html)

    def test_daily_payload_and_html(self) -> None:
        daily = pd.DataFrame(
            [
                {
                    "trade_date": "2026-12-14",
                    "open": 2.0,
                    "high": 2.2,
                    "low": 1.9,
                    "close": 2.1,
                    "volume": 100000,
                    "sma_20": 2.05,
                    "gap_pct": 1.5,
                    "day_return_pct": 5.0,
                },
                {
                    "trade_date": "2026-12-15",
                    "open": 3.0,
                    "high": 6.0,
                    "low": 2.8,
                    "close": 5.0,
                    "volume": 50000000,
                    "sma_20": 2.25,
                    "gap_pct": 42.8,
                    "day_return_pct": 138.1,
                },
            ]
        )
        payload = prepare_daily_tv_payload(daily, "2026-12-15")
        self.assertEqual(len(payload["markers"]), 1)
        self.assertEqual(payload["markers"][0]["time"], "2026-12-15")
        html = render_daily_tv_html(daily, "NWGL", "2026-12-15")
        self.assertIn("Gap Day", html)


if __name__ == "__main__":
    unittest.main()
