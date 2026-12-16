"""End-to-end Stage 1 research pipeline: ticks -> bars -> order flow -> states -> forward odds."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from orderflow.config import AppConfig
from orderflow.features.bars import build_all_bar_sets
from orderflow.features.orderflow import compute_orderflow_features
from orderflow.research.odds import attach_forward_outcomes, compute_odds_table
from orderflow.states import RuleStateDetector, StateDetectorRegistry, UnsupervisedRegimeDetector


def build_default_registry(config: AppConfig) -> StateDetectorRegistry:
    registry = StateDetectorRegistry()
    registry.register("rule", RuleStateDetector(config.states.rule_states, include_parabolic=True))
    if config.states.unsupervised_states.enabled:
        registry.register("unsupervised", UnsupervisedRegimeDetector(config.states.unsupervised_states))
    return registry


class ResearchPipeline:
    """Processes cached nanosecond tbbo ticks into multi-timeframe states & Long/Short odds."""

    def __init__(self, config: AppConfig, registry: StateDetectorRegistry | None = None) -> None:
        self.config = config
        self.config.storage.ensure_dirs()
        self.registry = registry or build_default_registry(config)

    def analyze_ticks(
        self,
        ticks_df: pd.DataFrame,
        symbol: str,
        trade_date: str,
    ) -> pd.DataFrame:
        """Build 10s/1m/5m/volume/tick bars, score order flow, detect states, and attach outcomes."""
        if ticks_df.empty:
            return pd.DataFrame()

        bar_sets: dict[str, pd.DataFrame] = build_all_bar_sets(
            ticks_df=ticks_df,
            timeframes=self.config.bars.timeframes,
            volume_bar_shares=self.config.bars.volume_bar_shares,
            tick_bar_trades=self.config.bars.tick_bar_trades,
        )

        all_segments: list[pd.DataFrame] = []
        for bar_kind, bars_df in bar_sets.items():
            if bars_df.empty:
                continue
            scored = compute_orderflow_features(bars_df, self.config.states.orderflow_weights)
            with_fwd = attach_forward_outcomes(scored, self.config.research.forward_horizons_sec)
            for annotated in self.registry.run_all(
                with_fwd, symbol=symbol, trade_date=trade_date, bar_kind=bar_kind
            ):
                all_segments.append(annotated)

        if not all_segments:
            return pd.DataFrame()
        return pd.concat(all_segments, ignore_index=True)

    def segments_output_path(self, symbol: str, trade_date: str) -> Path:
        return self.config.storage.processed_dir / f"{trade_date}_{symbol.upper()}_states.parquet"

    def save_segments(self, segments_df: pd.DataFrame, symbol: str, trade_date: str) -> Path:
        pq_path = self.segments_output_path(symbol, trade_date)
        pq_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            segments_df.to_parquet(pq_path, index=False)
            return pq_path
        except Exception:
            csv_path = pq_path.with_suffix(".csv")
            segments_df.to_csv(csv_path, index=False)
            return csv_path

    def load_all_processed_segments(self) -> pd.DataFrame:
        proc_dir = self.config.storage.processed_dir
        frames: list[pd.DataFrame] = []
        if proc_dir.exists():
            for path in sorted(proc_dir.glob("*_states.parquet")):
                try:
                    frames.append(pd.read_parquet(path))
                except Exception:
                    pass
            for path in sorted(proc_dir.glob("*_states.csv")):
                if not path.with_suffix(".parquet").exists():
                    frames.append(pd.read_csv(path))
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    def summarize_odds(
        self,
        segments_df: pd.DataFrame,
        horizon_sec: int = 300,
    ) -> pd.DataFrame:
        return compute_odds_table(
            segments_df=segments_df,
            horizon_sec=horizon_sec,
            target_pct=self.config.research.target_move_pct,
            stop_pct=self.config.research.stop_move_pct,
        )
