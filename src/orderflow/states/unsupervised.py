"""Unsupervised ML regime clustering to discover latent intraday market states."""

from __future__ import annotations

import numpy as np
import pandas as pd

from orderflow.config import UnsupervisedStatesConfig
from orderflow.states.base import StateDetector


def _kmeans_numpy(x: np.ndarray, k: int, seed: int = 42, max_iter: int = 50) -> np.ndarray:
    """Deterministic lightweight K-Means fallback when scikit-learn is unavailable."""
    rng = np.random.default_rng(seed)
    n = x.shape[0]
    if n <= k:
        return np.arange(n, dtype=int)
    init_idx = rng.choice(n, size=k, replace=False)
    centers = x[init_idx].copy()
    labels = np.zeros(n, dtype=int)

    for _ in range(max_iter):
        dists = np.linalg.norm(x[:, None, :] - centers[None, :, :], axis=2)
        new_labels = np.argmin(dists, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for cid in range(k):
            mask = labels == cid
            if mask.any():
                centers[cid] = x[mask].mean(axis=0)
    return labels


class UnsupervisedRegimeDetector(StateDetector):
    """Clusters standardized price + order flow features into latent market regimes."""

    detector_type = "unsupervised"

    def __init__(self, config: UnsupervisedStatesConfig | None = None) -> None:
        self.config = config or UnsupervisedStatesConfig()

    def detect(
        self,
        bars_df: pd.DataFrame,
        symbol: str,
        trade_date: str,
        bar_kind: str,
    ) -> pd.DataFrame:
        if bars_df.empty or not self.config.enabled:
            return pd.DataFrame()

        df = bars_df.sort_values("bar_index").reset_index(drop=True).copy()
        n_rows = len(df)
        k = min(self.config.n_regimes, max(1, n_rows // 3))

        feat_cols: list[str] = [c for c in self.config.features if c in df.columns]
        if not feat_cols or k <= 1:
            df["symbol"] = symbol.upper()
            df["trade_date"] = trade_date
            df["detector_id"] = f"ml_{bar_kind}"
            df["state_label"] = "regime_0"
            return df

        x_raw = df[feat_cols].astype(float).fillna(0.0).to_numpy()
        means = x_raw.mean(axis=0)
        stds = np.where(x_raw.std(axis=0) > 1e-9, x_raw.std(axis=0), 1.0)
        x_scaled = (x_raw - means) / stds

        raw_cluster = self._fit_predict(x_scaled, k)

        # Deterministic ordering of regime IDs by mean orderflow_score (from bearish -> bullish)
        score_col = df["orderflow_score"].to_numpy() if "orderflow_score" in df.columns else np.zeros(n_rows)
        cluster_means = {
            cid: float(score_col[raw_cluster == cid].mean()) if (raw_cluster == cid).any() else 0.0
            for cid in range(k)
        }
        ordered_cids = sorted(cluster_means.keys(), key=lambda c: cluster_means[c])
        remap = {old_cid: f"regime_{rank}" for rank, old_cid in enumerate(ordered_cids)}

        df["symbol"] = symbol.upper()
        df["trade_date"] = trade_date
        df["detector_id"] = f"ml_{bar_kind}"
        df["state_label"] = [remap[int(c)] for c in raw_cluster]
        return df

    def _fit_predict(self, x_scaled: np.ndarray, k: int) -> np.ndarray:
        try:
            from sklearn.mixture import GaussianMixture

            gmm = GaussianMixture(
                n_components=k,
                covariance_type="diag",
                random_state=self.config.random_state,
                n_init=3,
            )
            return gmm.fit_predict(x_scaled)
        except Exception:
            return _kmeans_numpy(x_scaled, k=k, seed=self.config.random_state)
