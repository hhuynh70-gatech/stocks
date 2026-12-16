"""Base abstractions and registry for pluggable Market State detectors."""

from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd


class StateDetector(ABC):
    """Interface implemented by rule-based and ML market state detectors."""

    detector_type: str = "base"

    @abstractmethod
    def detect(
        self,
        bars_df: pd.DataFrame,
        symbol: str,
        trade_date: str,
        bar_kind: str,
    ) -> pd.DataFrame:
        """Return `bars_df` annotated with `detector_id`, `state_label`, `symbol`, `trade_date`."""


class StateDetectorRegistry:
    """Registry allowing new market states & detectors to be plugged in cleanly."""

    def __init__(self) -> None:
        self._detectors: dict[str, StateDetector] = {}

    def register(self, name: str, detector: StateDetector) -> None:
        self._detectors[name] = detector

    def get(self, name: str) -> StateDetector:
        if name not in self._detectors:
            raise KeyError(f"Unknown state detector '{name}'. Registered: {list(self._detectors)}")
        return self._detectors[name]

    def list_names(self) -> list[str]:
        return list(self._detectors.keys())

    def run_all(
        self,
        bars_df: pd.DataFrame,
        symbol: str,
        trade_date: str,
        bar_kind: str,
    ) -> list[pd.DataFrame]:
        outputs: list[pd.DataFrame] = []
        for detector in self._detectors.values():
            annotated = detector.detect(bars_df, symbol=symbol, trade_date=trade_date, bar_kind=bar_kind)
            if not annotated.empty:
                outputs.append(annotated)
        return outputs
