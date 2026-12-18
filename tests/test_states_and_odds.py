from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from orderflow.config import load_config
from orderflow.research import ResearchPipeline


def _trend_and_consolidation_ticks() -> pd.DataFrame:
    base_ns = 1_765_377_000_000_000_000
    rows = []
    px = 4.00
    # 40 bars of 10s (400s total), 10 ticks per 10s bar = 400 ticks
    for b in range(40):
        for t in range(10):
            ts = base_ns + (b * 10 + t) * 1_000_000_000
            if b < 15:
                # Strong uptrend with buy aggression
                px += 0.015
                side = "B"
            elif b < 28:
                # Tight consolidation
                px += 0.002 if t % 2 == 0 else -0.002
                side = "B" if t % 2 == 0 else "A"
            else:
                # Sharp downtrend with sell aggression
                px -= 0.018
                side = "A"
            rows.append(
                {
                    "ts_event_ns": ts,
                    "symbol": "TEST",
                    "price": round(px, 4),
                    "size": 300,
                    "side": side,
                    "inferred_side": side,
                    "bid_px": round(px - 0.01, 4),
                    "ask_px": round(px + 0.01, 4),
                    "bid_sz": 200,
                    "ask_sz": 200,
                    "spread_bps": 25.0,
                }
            )
    return pd.DataFrame(rows)


class TestStatesAndOddsPipeline(unittest.TestCase):
    def test_end_to_end_pipeline_detects_states_and_computes_odds(self) -> None:
        root = Path(__file__).resolve().parents[1]
        cfg = load_config(project_root=root)
        with tempfile.TemporaryDirectory() as tmp:
            cfg.storage.processed_dir = Path(tmp)
            cfg.research.forward_horizons_sec = [30, 60]
            cfg.research.target_move_pct = 2.0
            cfg.research.stop_move_pct = 3.0

            pipeline = ResearchPipeline(cfg)
            ticks = _trend_and_consolidation_ticks()
            segments = pipeline.analyze_ticks(ticks, symbol="TEST", trade_date="2025-12-10")

            self.assertFalse(segments.empty)
            detectors = set(segments["detector_id"].unique())
            self.assertIn("rule_10s", detectors)
            self.assertIn("ml_10s", detectors)

            rule_10s = segments[segments["detector_id"] == "rule_10s"]
            states_seen = set(rule_10s["state_label"].unique())
            self.assertIn("uptrending", states_seen)
            self.assertIn("downtrending", states_seen)

            ml_10s = segments[segments["detector_id"] == "ml_10s"]
            ml_states = set(ml_10s["state_label"].unique())
            self.assertIn("bull_tape_surge", ml_states)
            self.assertIn("bear_tape_flush", ml_states)
            bull_mean = ml_10s[ml_10s["state_label"] == "bull_tape_surge"]["orderflow_score"].mean()
            bear_mean = ml_10s[ml_10s["state_label"] == "bear_tape_flush"]["orderflow_score"].mean()
            self.assertGreater(bull_mean, bear_mean)

            odds = pipeline.summarize_odds(segments, horizon_sec=60)
            self.assertFalse(odds.empty)
            self.assertIn("long_win_rate_pct", odds.columns)
            self.assertIn("short_win_rate_pct", odds.columns)


if __name__ == "__main__":
    unittest.main()
