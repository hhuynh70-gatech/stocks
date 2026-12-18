"""Sticky Gaussian Hidden Markov Model (HMM) for unsupervised tape speed & trend regimes."""

from __future__ import annotations

import numpy as np
import pandas as pd

from orderflow.config import UnsupervisedStatesConfig
from orderflow.states.base import StateDetector


def _kmeans_init(x: np.ndarray, k: int, seed: int = 42, max_iter: int = 20) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic K-Means++ / quantile initialization for HMM state centroids."""
    rng = np.random.default_rng(seed)
    n, d = x.shape
    if n <= k:
        means = np.zeros((k, d), dtype=float)
        means[:n] = x
        return means, np.ones((k, d), dtype=float)

    # Seed first center randomly, then farthest-point seeding for spread
    centers = [x[int(rng.integers(0, n))].copy()]
    for _ in range(1, k):
        dists = np.min(
            np.stack([np.sum((x - c) ** 2, axis=1) for c in centers], axis=1),
            axis=1,
        )
        probs = dists / max(float(dists.sum()), 1e-12)
        next_ix = int(rng.choice(n, p=probs))
        centers.append(x[next_ix].copy())
    c_arr = np.stack(centers, axis=0)

    labels = np.zeros(n, dtype=int)
    for _ in range(max_iter):
        dists = np.linalg.norm(x[:, None, :] - c_arr[None, :, :], axis=2)
        new_labels = np.argmin(dists, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for cid in range(k):
            mask = labels == cid
            if mask.any():
                c_arr[cid] = x[mask].mean(axis=0)

    vars_ = np.ones((k, d), dtype=float)
    for cid in range(k):
        mask = labels == cid
        if mask.sum() >= 2:
            vars_[cid] = np.maximum(x[mask].var(axis=0), 0.05)
    return c_arr, vars_


class StickyGaussianHMM:
    """Diagonal-covariance Gaussian HMM with sticky self-transitions & Viterbi decoding."""

    def __init__(
        self,
        n_states: int = 4,
        sticky_kappa: float = 2.0,
        n_iter: int = 25,
        min_var: float = 0.02,
        random_state: int = 42,
    ) -> None:
        self.n_states = n_states
        self.sticky_kappa = sticky_kappa
        self.n_iter = n_iter
        self.min_var = min_var
        self.random_state = random_state

        self.startprob_: np.ndarray | None = None
        self.transmat_: np.ndarray | None = None
        self.means_: np.ndarray | None = None
        self.vars_: np.ndarray | None = None

    def _log_emissions(self, x: np.ndarray) -> np.ndarray:
        assert self.means_ is not None and self.vars_ is not None
        # x: (T, D), means: (K, D), vars: (K, D) -> (T, K)
        diff = x[:, None, :] - self.means_[None, :, :]
        log_det = np.sum(np.log(2.0 * np.pi * self.vars_), axis=1)
        quad = np.sum((diff * diff) / self.vars_[None, :, :], axis=2)
        return -0.5 * (log_det[None, :] + quad)

    def fit(self, sequences: list[np.ndarray]) -> StickyGaussianHMM:
        """Fit HMM parameters across one or more continuous sequences (e.g. pooled stocks)."""
        non_empty = [s for s in sequences if len(s) >= 2]
        if not non_empty:
            raise ValueError("Need at least one sequence with >= 2 observations to fit HMM.")

        stacked = np.vstack(non_empty)
        k = self.n_states
        self.means_, self.vars_ = _kmeans_init(stacked, k=k, seed=self.random_state)
        self.vars_ = np.maximum(self.vars_, self.min_var)
        self.startprob_ = np.full(k, 1.0 / k, dtype=float)

        off_diag = 0.15 / max(k - 1, 1) if k > 1 else 0.0
        self.transmat_ = np.full((k, k), off_diag, dtype=float)
        np.fill_diagonal(self.transmat_, 0.85 if k > 1 else 1.0)

        total_obs = sum(len(s) for s in non_empty)
        sticky_prior = self.sticky_kappa * (total_obs / max(k, 1)) * 0.05

        prev_ll = -np.inf
        for _ in range(self.n_iter):
            gamma_sum = np.zeros(k, dtype=float)
            gamma_x = np.zeros((k, stacked.shape[1]), dtype=float)
            gamma_x2 = np.zeros((k, stacked.shape[1]), dtype=float)
            xi_sum = np.zeros((k, k), dtype=float)
            start_acc = np.zeros(k, dtype=float)
            total_ll = 0.0

            for x in non_empty:
                t_len = len(x)
                log_b = self._log_emissions(x)
                max_lb = np.max(log_b, axis=1, keepdims=True)
                b_scaled = np.exp(log_b - max_lb)

                # Scaled forward pass
                alpha = np.zeros((t_len, k), dtype=float)
                scales = np.zeros(t_len, dtype=float)
                alpha[0] = self.startprob_ * b_scaled[0]
                scales[0] = max(float(alpha[0].sum()), 1e-300)
                alpha[0] /= scales[0]

                for t in range(1, t_len):
                    alpha[t] = (alpha[t - 1] @ self.transmat_) * b_scaled[t]
                    scales[t] = max(float(alpha[t].sum()), 1e-300)
                    alpha[t] /= scales[t]

                total_ll += float(np.sum(np.log(scales) + max_lb[:, 0]))

                # Scaled backward pass
                beta = np.ones((t_len, k), dtype=float)
                for t in range(t_len - 2, -1, -1):
                    beta[t] = self.transmat_ @ (b_scaled[t + 1] * beta[t + 1])
                    beta[t] /= max(scales[t + 1], 1e-300)

                gamma = alpha * beta
                gamma /= np.maximum(gamma.sum(axis=1, keepdims=True), 1e-300)

                start_acc += gamma[0]
                gamma_sum += gamma.sum(axis=0)
                gamma_x += gamma.T @ x
                gamma_x2 += gamma.T @ (x * x)

                for t in range(t_len - 1):
                    xi_t = (
                        alpha[t][:, None]
                        * self.transmat_
                        * (b_scaled[t + 1] * beta[t + 1])[None, :]
                    ) / max(scales[t + 1], 1e-300)
                    xi_sum += xi_t

            # M-step
            self.startprob_ = np.maximum(start_acc / max(start_acc.sum(), 1e-12), 1e-6)
            self.startprob_ /= self.startprob_.sum()

            xi_prior = xi_sum + np.eye(k) * sticky_prior + 1e-4
            self.transmat_ = xi_prior / np.maximum(xi_prior.sum(axis=1, keepdims=True), 1e-12)

            denom = np.maximum(gamma_sum[:, None], 1e-6)
            self.means_ = gamma_x / denom
            raw_var = (gamma_x2 / denom) - (self.means_ * self.means_)
            self.vars_ = np.maximum(raw_var, self.min_var)

            if abs(total_ll - prev_ll) < 1e-3:
                break
            prev_ll = total_ll

        return self

    def predict_viterbi(self, x: np.ndarray) -> np.ndarray:
        """Decode the most probable state path using log-space Viterbi."""
        assert self.startprob_ is not None and self.transmat_ is not None
        t_len = len(x)
        k = self.n_states
        if t_len == 0:
            return np.array([], dtype=int)

        log_start = np.log(np.maximum(self.startprob_, 1e-12))
        log_trans = np.log(np.maximum(self.transmat_, 1e-12))
        log_b = self._log_emissions(x)

        dp = np.zeros((t_len, k), dtype=float)
        ptr = np.zeros((t_len, k), dtype=int)
        dp[0] = log_start + log_b[0]

        for t in range(1, t_len):
            scores = dp[t - 1][:, None] + log_trans
            ptr[t] = np.argmax(scores, axis=0)
            dp[t] = scores[ptr[t], np.arange(k)] + log_b[t]

        states = np.zeros(t_len, dtype=int)
        states[-1] = int(np.argmax(dp[-1]))
        for t in range(t_len - 2, -1, -1):
            states[t] = ptr[t + 1, states[t + 1]]
        return states


def _assign_semantic_labels(df: pd.DataFrame, state_ids: np.ndarray, k: int) -> dict[int, str]:
    """Map discovered HMM state IDs to consistent physical tape labels from their centroids."""
    present = sorted({int(s) for s in state_ids})
    if len(present) == 1:
        return {present[0]: "quiet_consolidation"}

    flow_col = df["flow_trend"].to_numpy() if "flow_trend" in df.columns else df["orderflow_score"].to_numpy() / 100.0
    price_col = df["price_trend_pct"].to_numpy() if "price_trend_pct" in df.columns else df["return_pct"].to_numpy()
    spd_col = df["signed_tape_speed"].to_numpy() if "signed_tape_speed" in df.columns else np.zeros(len(df))
    rel_col = df["speed_rel"].to_numpy() if "speed_rel" in df.columns else np.ones(len(df))

    stats: dict[int, dict[str, float]] = {}
    for cid in present:
        mask = state_ids == cid
        mean_flow = float(flow_col[mask].mean())
        mean_price = float(price_col[mask].mean())
        mean_signed_spd = float(spd_col[mask].mean())
        mean_rel = float(rel_col[mask].mean())
        bull_score = mean_flow + float(np.tanh(mean_price / 1.5)) + mean_signed_spd
        stats[cid] = {
            "bull_score": bull_score,
            "speed_rel": mean_rel,
        }

    mapping: dict[int, str] = {}
    remaining = set(present)

    # 1. Strongest directional bullish tape surge
    bull_cid = max(remaining, key=lambda c: stats[c]["bull_score"])
    mapping[bull_cid] = "bull_tape_surge"
    remaining.remove(bull_cid)

    # 2. Strongest directional bearish flush
    if remaining:
        bear_cid = min(remaining, key=lambda c: stats[c]["bull_score"])
        mapping[bear_cid] = "bear_tape_flush"
        remaining.remove(bear_cid)

    # 3. Slowest tape -> quiet consolidation
    if remaining:
        quiet_cid = min(remaining, key=lambda c: stats[c]["speed_rel"])
        mapping[quiet_cid] = "quiet_consolidation"
        remaining.remove(quiet_cid)

    # 4. Remaining high-speed mixed/divergent state -> chop / absorption
    for idx, cid in enumerate(sorted(remaining, key=lambda c: -stats[c]["speed_rel"])):
        mapping[cid] = "chop_absorption" if idx == 0 else f"chop_absorption_{idx + 1}"

    return mapping


class UnsupervisedRegimeDetector(StateDetector):
    """Sticky Gaussian HMM discovering tape speed, trend, and absorption regimes."""

    detector_type = "unsupervised"

    def __init__(self, config: UnsupervisedStatesConfig | None = None) -> None:
        self.config = config or UnsupervisedStatesConfig()

    def _extract_scaled(self, df: pd.DataFrame, feat_cols: list[str]) -> np.ndarray:
        x_raw = df[feat_cols].astype(float).fillna(0.0).to_numpy()
        means = x_raw.mean(axis=0)
        stds = np.where(x_raw.std(axis=0) > 1e-9, x_raw.std(axis=0), 1.0)
        return (x_raw - means) / stds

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
        k = min(self.config.n_regimes, max(1, n_rows // 6))

        feat_cols = [c for c in self.config.features if c in df.columns]
        if not feat_cols or k <= 1 or n_rows < 6:
            df["symbol"] = symbol.upper()
            df["trade_date"] = trade_date
            df["detector_id"] = f"ml_{bar_kind}"
            df["state_label"] = "quiet_consolidation"
            return df

        x_scaled = self._extract_scaled(df, feat_cols)
        hmm = StickyGaussianHMM(
            n_states=k,
            sticky_kappa=self.config.sticky_kappa,
            random_state=self.config.random_state,
        )
        hmm.fit([x_scaled])
        raw_states = hmm.predict_viterbi(x_scaled)
        label_map = _assign_semantic_labels(df, raw_states, k)

        df["symbol"] = symbol.upper()
        df["trade_date"] = trade_date
        df["detector_id"] = f"ml_{bar_kind}"
        df["state_label"] = [label_map[int(s)] for s in raw_states]
        return df
