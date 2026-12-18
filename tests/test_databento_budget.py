from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from orderflow.config import load_config
from orderflow.data.databento_client import (
    DatabentoIngestor,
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

    def test_download_approved_execute_records_manifest_and_caches(self) -> None:
        class _FakeMetadata:
            def get_cost(self, **_kwargs) -> float:
                return 0.005

            def get_billable_size(self, **_kwargs) -> int:
                return 4096

        class _FakeStore:
            def __init__(self, df: pd.DataFrame) -> None:
                self._df = df

            def to_df(self) -> pd.DataFrame:
                return self._df

        class _FakeTimeseries:
            def __init__(self, df: pd.DataFrame) -> None:
                self._df = df
                self.calls = 0

            def get_range(self, path: str, **_kwargs) -> _FakeStore:
                self.calls += 1
                Path(path).write_bytes(b"fake-dbn")
                return _FakeStore(self._df)

        class _FakeClient:
            def __init__(self, df: pd.DataFrame) -> None:
                self.metadata = _FakeMetadata()
                self.timeseries = _FakeTimeseries(df)

        raw_df = pd.DataFrame(
            {
                "ts_event": pd.to_datetime(["2025-12-10T14:30:00Z", "2025-12-10T14:30:01Z"]),
                "price": [2.50, 2.55],
                "size": [100, 200],
                "side": ["B", "B"],
                "bid_px_00": [2.49, 2.54],
                "ask_px_00": [2.50, 2.55],
                "bid_sz_00": [300, 300],
                "ask_sz_00": [100, 200],
            }
        )
        root = Path(__file__).resolve().parents[1]
        cfg = load_config(project_root=root)
        with tempfile.TemporaryDirectory() as tmp:
            t_root = Path(tmp)
            cfg.storage.raw_dbn_dir = t_root / "raw"
            cfg.storage.parquet_ticks_dir = t_root / "pq"
            cfg.storage.parquet_daily_dir = t_root / "daily"
            cfg.storage.processed_dir = t_root / "proc"
            cfg.storage.manifest_db_path = t_root / "manifest.sqlite"
            cfg.databento.datasets = ["ARCX.PILLAR", "EDGX.PITCH"]

            fake = _FakeClient(raw_df)
            ingestor = DatabentoIngestor(cfg, client=fake)
            cand = GapperCandidate(
                trade_date="2025-12-10", symbol="NWGL", prev_close=1.0, open_price=2.0,
                high_price=3.0, close_price=2.8, volume=1_000_000, gain_pct=200.0,
                gain_tier=GainTier.TIER_70_PLUS, float_tier=FloatTier.NANO, priority_rank=1,
            )

            res1 = ingestor.download_approved([cand], execute=True)
            self.assertTrue(res1[0].approved)
            self.assertEqual(fake.timeseries.calls, 2)
            self.assertAlmostEqual(ingestor.manifest.total_spent_usd(), 0.010, places=6)

            ticks = ingestor.load_cached_ticks("NWGL", "2025-12-10")
            self.assertEqual(len(ticks), 4)
            self.assertEqual(set(ticks["venue"]), {"ARCX.PILLAR", "EDGX.PITCH"})

            # Second run must skip download completely because all venues are cached
            res2 = ingestor.download_approved([cand], execute=True)
            self.assertTrue(res2[0].already_cached)
            self.assertEqual(fake.timeseries.calls, 2)


if __name__ == "__main__":
    unittest.main()
