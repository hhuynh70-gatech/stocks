"""Cost-guarded Databento historical tbbo downloader & local DBN/Parquet normalizer."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytz

from orderflow.config import AppConfig
from orderflow.data.manifest import DownloadManifest
from orderflow.models import CostEstimate, GapperCandidate


def session_window_utc(
    trade_date: str,
    start_et: str = "04:00:00",
    end_et: str = "20:00:00",
    tz_name: str = "America/New_York",
) -> tuple[str, str]:
    """Convert an Eastern Time trading session window to UTC ISO-8601 strings."""
    tz = pytz.timezone(tz_name)
    start_local = tz.localize(datetime.strptime(f"{trade_date} {start_et}", "%Y-%m-%d %H:%M:%S"))
    end_local = tz.localize(datetime.strptime(f"{trade_date} {end_et}", "%Y-%m-%d %H:%M:%S"))
    start_utc = start_local.astimezone(pytz.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_utc = end_local.astimezone(pytz.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return start_utc, end_utc


def normalize_tbbo_dataframe(raw_df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Normalize Databento `tbbo` DataFrame into canonical nanosecond tick format.

    Applies a Lee-Ready midpoint fallback when Databento `side == 'N'`.
    """
    if raw_df.empty:
        return pd.DataFrame(
            columns=[
                "ts_event_ns",
                "symbol",
                "price",
                "size",
                "side",
                "inferred_side",
                "bid_px",
                "ask_px",
                "bid_sz",
                "ask_sz",
                "spread_bps",
            ]
        )

    df = raw_df.copy()
    if "ts_event" in df.columns:
        ts_series = pd.to_datetime(df["ts_event"], utc=True)
        ts_ns = ts_series.astype("int64")
    elif isinstance(df.index, pd.DatetimeIndex):
        ts_series = df.index.tz_convert("UTC") if df.index.tz else df.index.tz_localize("UTC")
        ts_ns = ts_series.astype("int64")
    else:
        raise ValueError("Databento tbbo frame missing `ts_event` timestamp column or index.")

    bid_col = "bid_px_00" if "bid_px_00" in df.columns else "bid_px"
    ask_col = "ask_px_00" if "ask_px_00" in df.columns else "ask_px"
    bid_sz_col = "bid_sz_00" if "bid_sz_00" in df.columns else "bid_sz"
    ask_sz_col = "ask_sz_00" if "ask_sz_00" in df.columns else "ask_sz"

    price = df["price"].astype(float).to_numpy()
    size = df["size"].astype(int).to_numpy()
    bid_px = df[bid_col].astype(float).to_numpy() if bid_col in df.columns else np.full(len(df), np.nan)
    ask_px = df[ask_col].astype(float).to_numpy() if ask_col in df.columns else np.full(len(df), np.nan)
    bid_sz = df[bid_sz_col].astype(int).to_numpy() if bid_sz_col in df.columns else np.zeros(len(df), dtype=int)
    ask_sz = df[ask_sz_col].astype(int).to_numpy() if ask_sz_col in df.columns else np.zeros(len(df), dtype=int)

    raw_side = df["side"].astype(str).str.upper().to_numpy() if "side" in df.columns else np.full(len(df), "N")
    inferred_side = raw_side.copy()

    # Lee-Ready quote rule fallback for neutral/unknown sides (`N`)
    neutral_mask = ~np.isin(inferred_side, ["B", "A"])
    if neutral_mask.any():
        mid = (bid_px + ask_px) / 2.0
        valid_quote = neutral_mask & np.isfinite(mid) & (ask_px > 0) & (bid_px > 0)
        buy_mask = valid_quote & (price >= mid)
        sell_mask = valid_quote & (price < mid)
        inferred_side[buy_mask] = "B"
        inferred_side[sell_mask] = "A"

    mid_safe = np.where((bid_px > 0) & (ask_px > 0), (bid_px + ask_px) / 2.0, np.nan)
    spread_bps = np.where(
        np.isfinite(mid_safe) & (mid_safe > 0),
        ((ask_px - bid_px) / mid_safe) * 10_000.0,
        0.0,
    )

    out = pd.DataFrame(
        {
            "ts_event_ns": np.asarray(ts_ns, dtype=np.int64),
            "symbol": symbol.upper(),
            "price": price,
            "size": size,
            "side": raw_side,
            "inferred_side": inferred_side,
            "bid_px": bid_px,
            "ask_px": ask_px,
            "bid_sz": bid_sz,
            "ask_sz": ask_sz,
            "spread_bps": np.nan_to_num(spread_bps, nan=0.0),
        }
    )
    return out.sort_values("ts_event_ns").reset_index(drop=True)


def evaluate_budget_guardrails(
    candidates: list[GapperCandidate],
    raw_estimates: list[tuple[str, str, int, float, bool]],
    max_per_symbol_day_usd: float,
    max_per_run_usd: float,
    max_total_spend_usd: float,
    already_spent_usd: float,
    dataset: str,
    schema_name: str,
) -> list[CostEstimate]:
    """Apply tiered budget caps across prioritized candidates (pure, testable logic).

    `raw_estimates` entries: `(symbol, trade_date, billable_bytes, est_cost_usd, already_cached)`.
    """
    est_map = {(sym.upper(), dt): (b, c, cached) for sym, dt, b, c, cached in raw_estimates}
    ordered = sorted(candidates, key=lambda c: c.priority_rank)

    results: list[CostEstimate] = []
    run_cost = 0.0
    remaining_total = max(0.0, max_total_spend_usd - already_spent_usd)

    for cand in ordered:
        key = (cand.symbol.upper(), cand.trade_date)
        billable_bytes, est_cost, already_cached = est_map.get(key, (0, 0.0, False))

        if already_cached:
            results.append(
                CostEstimate(
                    symbol=cand.symbol.upper(),
                    trade_date=cand.trade_date,
                    dataset=dataset,
                    schema_name=schema_name,
                    estimated_bytes=billable_bytes,
                    estimated_cost_usd=0.0,
                    already_cached=True,
                    approved=False,
                    rejection_reason="Already cached locally (skipped download)",
                )
            )
            continue

        reason: str | None = None
        if est_cost > max_per_symbol_day_usd:
            reason = (
                f"Symbol-day cost ${est_cost:.4f} exceeds cap ${max_per_symbol_day_usd:.2f}"
            )
        elif run_cost + est_cost > max_per_run_usd:
            reason = (
                f"Run cumulative ${run_cost + est_cost:.4f} exceeds cap ${max_per_run_usd:.2f}"
            )
        elif est_cost > remaining_total:
            reason = (
                f"Total budget remaining ${remaining_total:.4f} insufficient for ${est_cost:.4f}"
            )

        approved = reason is None
        if approved:
            run_cost += est_cost
            remaining_total -= est_cost

        results.append(
            CostEstimate(
                symbol=cand.symbol.upper(),
                trade_date=cand.trade_date,
                dataset=dataset,
                schema_name=schema_name,
                estimated_bytes=billable_bytes,
                estimated_cost_usd=est_cost,
                already_cached=False,
                approved=approved,
                rejection_reason=reason,
            )
        )

    return results


class DatabentoIngestor:
    """Cost-guarded historical downloader that caches raw `.dbn.zst` + Parquet locally."""

    def __init__(self, config: AppConfig, client: Any | None = None) -> None:
        self.config = config
        self.config.storage.ensure_dirs()
        self.manifest = DownloadManifest(self.config.storage.manifest_db_path)
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = self.config.secrets.databento_api_key
        if not api_key:
            raise RuntimeError(
                "DATABENTO_API_KEY is not set. Add it to your `.env` file before calling Databento."
            )
        import databento as db

        self._client = db.Historical(api_key.get_secret_value())
        return self._client

    def raw_dbn_path(self, symbol: str, trade_date: str) -> Path:
        ds = self.config.databento.dataset.replace(".", "_")
        sc = self.config.databento.schema_name
        return (
            self.config.storage.raw_dbn_dir
            / ds
            / sc
            / trade_date
            / f"{symbol.upper()}.dbn.zst"
        )

    def parquet_path(self, symbol: str, trade_date: str) -> Path:
        return (
            self.config.storage.parquet_ticks_dir
            / trade_date
            / f"{symbol.upper()}.parquet"
        )

    def estimate_batch(self, candidates: list[GapperCandidate]) -> list[CostEstimate]:
        """Run Databento metadata cost + size checks without downloading ticks."""
        db_cfg = self.config.databento
        raw_estimates: list[tuple[str, str, int, float, bool]] = []
        client: Any | None = None

        for cand in sorted(candidates, key=lambda c: c.priority_rank):
            sym = cand.symbol.upper()
            dt = cand.trade_date
            if self.manifest.is_cached(db_cfg.dataset, db_cfg.schema_name, sym, dt):
                raw_estimates.append((sym, dt, 0, 0.0, True))
                continue

            if client is None:
                client = self._get_client()

            start_utc, end_utc = session_window_utc(
                dt, db_cfg.session_start_et, db_cfg.session_end_et, self.config.timezone
            )
            est_cost = float(
                client.metadata.get_cost(
                    dataset=db_cfg.dataset,
                    symbols=[sym],
                    schema=db_cfg.schema_name,
                    stype_in=db_cfg.stype_in,
                    start=start_utc,
                    end=end_utc,
                )
            )
            billable_bytes = int(
                client.metadata.get_billable_size(
                    dataset=db_cfg.dataset,
                    symbols=[sym],
                    schema=db_cfg.schema_name,
                    stype_in=db_cfg.stype_in,
                    start=start_utc,
                    end=end_utc,
                )
            )
            raw_estimates.append((sym, dt, billable_bytes, est_cost, False))

        budget = db_cfg.budget
        return evaluate_budget_guardrails(
            candidates=candidates,
            raw_estimates=raw_estimates,
            max_per_symbol_day_usd=budget.max_cost_per_symbol_day_usd,
            max_per_run_usd=budget.max_cost_per_run_usd,
            max_total_spend_usd=budget.max_total_spend_usd,
            already_spent_usd=self.manifest.total_spent_usd(),
            dataset=db_cfg.dataset,
            schema_name=db_cfg.schema_name,
        )

    def download_approved(
        self,
        candidates: list[GapperCandidate],
        execute: bool = False,
    ) -> list[CostEstimate]:
        """Dry-run by default (`execute=False`); downloads approved items when `execute=True`."""
        estimates = self.estimate_batch(candidates)
        if not execute:
            return estimates

        db_cfg = self.config.databento
        client = self._get_client()

        for est in estimates:
            if not est.approved or est.already_cached:
                continue

            raw_path = self.raw_dbn_path(est.symbol, est.trade_date)
            pq_path = self.parquet_path(est.symbol, est.trade_date)
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            pq_path.parent.mkdir(parents=True, exist_ok=True)

            start_utc, end_utc = session_window_utc(
                est.trade_date,
                db_cfg.session_start_et,
                db_cfg.session_end_et,
                self.config.timezone,
            )
            data = client.timeseries.get_range(
                dataset=db_cfg.dataset,
                symbols=[est.symbol],
                schema=db_cfg.schema_name,
                stype_in=db_cfg.stype_in,
                start=start_utc,
                end=end_utc,
                path=str(raw_path),
            )
            raw_df = data.to_df()
            norm_df = normalize_tbbo_dataframe(raw_df, est.symbol)
            norm_df.to_parquet(pq_path, index=False)

            self.manifest.record_download(
                dataset=db_cfg.dataset,
                schema_name=db_cfg.schema_name,
                symbol=est.symbol,
                trade_date=est.trade_date,
                raw_dbn_path=raw_path,
                parquet_path=pq_path,
                estimated_cost_usd=est.estimated_cost_usd,
                billable_bytes=est.billable_bytes,
                row_count=len(norm_df),
            )

        return estimates

    def load_cached_ticks(self, symbol: str, trade_date: str) -> pd.DataFrame:
        """Load cached ticks from Parquet (or re-normalize from raw `.dbn.zst` without API calls)."""
        pq_path = self.parquet_path(symbol, trade_date)
        if pq_path.exists():
            return pd.read_parquet(pq_path)

        raw_path = self.raw_dbn_path(symbol, trade_date)
        if raw_path.exists():
            import databento as db

            store = db.DBNStore.from_file(str(raw_path))
            norm_df = normalize_tbbo_dataframe(store.to_df(), symbol)
            pq_path.parent.mkdir(parents=True, exist_ok=True)
            norm_df.to_parquet(pq_path, index=False)
            return norm_df

        raise FileNotFoundError(
            f"No cached ticks found locally for {symbol.upper()} on {trade_date}."
        )
