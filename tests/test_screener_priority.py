from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from orderflow.config import ScreenerConfig
from orderflow.data.screener import load_csv_watchlist, screen_from_daily_bars
from orderflow.models import FloatTier, GainTier


class TestScreenerPriority(unittest.TestCase):
    def test_tiered_gain_and_float_priority_with_high_vol_exception(self) -> None:
        cfg = ScreenerConfig()
        bars = pd.DataFrame(
            [
                # Prev day
                {"symbol": "NANO", "trade_date": "2025-12-09", "open": 2.0, "high": 2.1, "low": 1.9, "close": 2.0, "volume": 100_000},
                {"symbol": "LOWF", "trade_date": "2025-12-09", "open": 3.0, "high": 3.1, "low": 2.9, "close": 3.0, "volume": 100_000},
                {"symbol": "MEDH", "trade_date": "2025-12-09", "open": 4.0, "high": 4.1, "low": 3.9, "close": 4.0, "volume": 100_000},
                {"symbol": "MEDL", "trade_date": "2025-12-09", "open": 4.0, "high": 4.1, "low": 3.9, "close": 4.0, "volume": 100_000},
                {"symbol": "TOOBIG", "trade_date": "2025-12-09", "open": 5.0, "high": 5.1, "low": 4.9, "close": 5.0, "volume": 100_000},
                # Target day 2025-12-10
                # NANO: +80%, float 800k -> Rank 1
                {"symbol": "NANO", "trade_date": "2025-12-10", "open": 2.5, "high": 3.6, "low": 2.4, "close": 3.2, "volume": 3_000_000},
                # LOWF: +55%, float 10M -> Rank 3 (tier 50%+)
                {"symbol": "LOWF", "trade_date": "2025-12-10", "open": 3.5, "high": 4.65, "low": 3.4, "close": 4.0, "volume": 2_000_000},
                # MEDH: +105%, float 50M, vol 15M (>= 10M exception) -> Rank 2 (tier 70%+, medium float)
                {"symbol": "MEDH", "trade_date": "2025-12-10", "open": 5.0, "high": 8.2, "low": 4.8, "close": 7.5, "volume": 15_000_000},
                # MEDL: +75%, float 50M, vol 4M (< 10M) -> Excluded
                {"symbol": "MEDL", "trade_date": "2025-12-10", "open": 5.0, "high": 7.0, "low": 4.8, "close": 6.0, "volume": 4_000_000},
                # TOOBIG: +80%, float 150M, vol 30M -> Excluded (>100M)
                {"symbol": "TOOBIG", "trade_date": "2025-12-10", "open": 6.0, "high": 9.0, "low": 5.9, "close": 8.5, "volume": 30_000_000},
            ]
        )

        floats = {
            "NANO": 800_000.0,
            "LOWF": 10_000_000.0,
            "MEDH": 50_000_000.0,
            "MEDL": 50_000_000.0,
            "TOOBIG": 150_000_000.0,
        }

        cands = screen_from_daily_bars(bars, lambda s: floats.get(s), cfg, target_dates=["2025-12-10"])
        syms = [c.symbol for c in cands]
        self.assertEqual(syms, ["NANO", "MEDH", "LOWF"])
        self.assertEqual(cands[0].gain_tier, GainTier.TIER_70_PLUS)
        self.assertEqual(cands[0].float_tier, FloatTier.NANO)
        self.assertEqual(cands[1].float_tier, FloatTier.MEDIUM_HIGH_VOL)
        self.assertEqual(cands[2].gain_tier, GainTier.TIER_50_PLUS)

    def test_csv_watchlist_override(self) -> None:
        cfg = ScreenerConfig()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wl.csv"
            p.write_text("date,symbol,float_shares,gain_pct,notes\n2025-12-10,abcd,750000,85.0,runner\n", encoding="utf-8")
            cands = load_csv_watchlist(p, cfg)
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0].symbol, "ABCD")
            self.assertEqual(cands[0].gain_tier, GainTier.TIER_70_PLUS)
            self.assertEqual(cands[0].float_tier, FloatTier.NANO)

    def test_min_dollar_volume_over_one_million_filter(self) -> None:
        cfg = ScreenerConfig()
        bars = pd.DataFrame(
            [
                {"symbol": "THIN", "trade_date": "2025-12-09", "open": 0.6, "high": 0.65, "low": 0.55, "close": 0.60, "volume": 100_000},
                {"symbol": "LIQUID", "trade_date": "2025-12-09", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.00, "volume": 100_000},
                # THIN: +100%, share vol 800k (>=500k) BUT dollar vol = 0.70 * 800k = $560k (<= $1M) -> Excluded
                {"symbol": "THIN", "trade_date": "2025-12-10", "open": 0.8, "high": 1.20, "low": 0.65, "close": 0.70, "volume": 800_000},
                # LIQUID: +100%, share vol 800k, dollar vol = 1.50 * 800k = $1.2M (> $1M) -> Included
                {"symbol": "LIQUID", "trade_date": "2025-12-10", "open": 1.2, "high": 2.00, "low": 1.15, "close": 1.50, "volume": 800_000},
            ]
        )
        floats = {"THIN": 500_000.0, "LIQUID": 500_000.0}
        cands = screen_from_daily_bars(bars, lambda s: floats.get(s), cfg, target_dates=["2025-12-10"])
        self.assertEqual([c.symbol for c in cands], ["LIQUID"])
        self.assertGreater(cands[0].dollar_volume, 1_000_000.0)


if __name__ == "__main__":
    unittest.main()
