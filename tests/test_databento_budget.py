from __future__ import annotations

import unittest

import pandas as pd

from orderflow.data.databento_client import (
    evaluate_budget_guardrails,
    normalize_tbbo_dataframe,
    session_window_utc,
)
from orderflow.models import FloatTier, GainTier, GapperCandidate


class TestDatabentoBudgetAndNormalization(unittest.TestCase):
    def test_extended_hours_utc_conversion_est_and_edt(self) -> None:
        # Winter EST (UTC-5): 04:00 ET -> 09:00Z, 20:00 ET -> next day 01:00Z
        s_est, e_est = session_window_utc("2025-12-10", "04:00:00", "20:00:00")
        self.assertEqual(s_est, "2025-12-10T09:00:00Z")
        self.assertEqual(e_est, "2025-12-11T01:00:00Z")

        # Summer EDT (UTC-4): 04:00 ET -> 08:00Z, 20:00 ET -> next day 00:00Z
        s_edt, e_edt = session_window_utc("2025-07-10", "04:00:00", "20:00:00")
        self.assertEqual(s_edt, "2025-07-10T08:00:00Z")
        self.assertEqual(e_edt, "2025-07-11T00:00:00Z")

    def test_tbbo_normalization_and_lee_ready_fallback(self) -> None:
        raw = pd.DataFrame(
            {
                "ts_event": pd.to_datetime(["2025-12-10T14:30:00.000000123Z", "2025-12-10T14:30:00.000000456Z"]),
                "price": [5.05, 5.01],
                "size": [200, 150],
                "side": ["N", "A"],
                "bid_px_00": [5.00, 5.00],
                "ask_px_00": [5.05, 5.05],
                "bid_sz_00": [300, 150],
                "ask_sz_00": [100, 400],
            }
        )
        norm = normalize_tbbo_dataframe(raw, "ABCD")
        self.assertEqual(list(norm["inferred_side"]), ["B", "A"])
        self.assertEqual(int(norm["ts_event_ns"].iloc[0]) % 1000, 123)
        self.assertGreater(norm["spread_bps"].iloc[0], 0.0)

    def test_budget_guardrails_reject_over_cap_and_skip_cached(self) -> None:
        cands = [
            GapperCandidate(
                trade_date="2025-12-10", symbol="CACHED", prev_close=1.0, open_price=2.0,
                high_price=2.5, close_price=2.2, volume=1_000_000, gain_pct=150.0,
                gain_tier=GainTier.TIER_70_PLUS, float_tier=FloatTier.NANO, priority_rank=1,
            ),
            GapperCandidate(
                trade_date="2025-12-10", symbol="OK1", prev_close=1.0, open_price=2.0,
                high_price=2.0, close_price=1.8, volume=1_000_000, gain_pct=100.0,
                gain_tier=GainTier.TIER_70_PLUS, float_tier=FloatTier.NANO, priority_rank=2,
            ),
            GapperCandidate(
                trade_date="2025-12-10", symbol="TOOMUCH", prev_close=1.0, open_price=2.0,
                high_price=1.9, close_price=1.7, volume=1_000_000, gain_pct=90.0,
                gain_tier=GainTier.TIER_70_PLUS, float_tier=FloatTier.LOW, priority_rank=3,
            ),
        ]
        estimates = [
            ("CACHED", "2025-12-10", 1000, 0.50, True),
            ("OK1", "2025-12-10", 50000, 0.80, False),
            ("TOOMUCH", "2025-12-10", 500000, 1.40, False),
        ]
        res = evaluate_budget_guardrails(
            candidates=cands,
            raw_estimates=estimates,
            max_per_symbol_day_usd=1.50,
            max_per_run_usd=1.50,
            max_total_spend_usd=10.00,
            already_spent_usd=0.0,
            dataset="EQUS.MINI",
            schema_name="tbbo",
        )
        by_sym = {r.symbol: r for r in res}
        self.assertTrue(by_sym["CACHED"].already_cached)
        self.assertFalse(by_sym["CACHED"].approved)
        self.assertTrue(by_sym["OK1"].approved)
        self.assertFalse(by_sym["TOOMUCH"].approved)
        self.assertIn("Run cumulative", by_sym["TOOMUCH"].rejection_reason)


if __name__ == "__main__":
    unittest.main()
