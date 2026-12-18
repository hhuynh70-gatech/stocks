"""Stage 1 Streamlit Research Dashboard using TradingView Lightweight Charts."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

try:
    from app.tv_charts import format_state_label, render_daily_tv_html, render_intraday_tv_html
except ModuleNotFoundError:
    from tv_charts import format_state_label, render_daily_tv_html, render_intraday_tv_html

from orderflow.config import load_config
from orderflow.data import DailyChartRepository, DownloadManifest
from orderflow.research import ResearchPipeline, compute_odds_table

BAR_ORDER = ["10s", "1m", "5m", "15m"]


def _split_detector_id(detector_id: str) -> tuple[str, str]:
    if detector_id.startswith("rule_"):
        return "rule", detector_id[len("rule_") :]
    if detector_id.startswith("ml_"):
        return "ml", detector_id[len("ml_") :]
    return "other", detector_id


def format_method_label(method: str) -> str:
    return {"rule": "Rule States", "ml": "HMM Tape Regimes"}.get(method, method)


def format_bar_label(bar_part: str) -> str:
    if bar_part.startswith("vol_"):
        return f"{int(bar_part[4:]):,}-Share Volume Bars"
    if bar_part.startswith("tick_"):
        return f"{int(bar_part[5:]):,}-Trade Tick Bars"
    return f"{bar_part} Bars"


def format_detector_label(detector_id: str) -> str:
    """Convert raw detector keys like `rule_15m` or `ml_1m` into readable UI labels."""
    method, bar_part = _split_detector_id(detector_id)
    if method == "other":
        return detector_id
    return f"{format_method_label(method)} · {format_bar_label(bar_part)}"


def _bar_sort_key(bar_part: str) -> tuple[int, str]:
    if bar_part in BAR_ORDER:
        return (BAR_ORDER.index(bar_part), bar_part)
    if bar_part.startswith("vol_"):
        return (100, bar_part)
    if bar_part.startswith("tick_"):
        return (101, bar_part)
    return (200, bar_part)


def _processed_mtime_token(processed_dir: Path) -> float:
    if not processed_dir.exists():
        return 0.0
    mtimes = [p.stat().st_mtime for p in processed_dir.glob("*_states.*")]
    return max(mtimes) if mtimes else 0.0


@st.cache_data(ttl=60)
def _load_segments_cached(root_str: str, _mtime_token: float) -> pd.DataFrame:
    cfg = load_config(project_root=Path(root_str))
    return ResearchPipeline(cfg).load_all_processed_segments()


@st.cache_data(ttl=300)
def _load_daily_cached(root_str: str, symbol: str) -> pd.DataFrame | None:
    cfg = load_config(project_root=Path(root_str))
    return DailyChartRepository(cfg).load_cached(symbol)


@st.cache_data(ttl=60)
def _compute_odds_cached(
    root_str: str,
    mtime_token: float,
    horizon_sec: int,
    target_pct: float,
    stop_pct: float,
) -> pd.DataFrame:
    segs = _load_segments_cached(root_str, mtime_token)
    odds = compute_odds_table(segs, horizon_sec=horizon_sec, target_pct=target_pct, stop_pct=stop_pct)
    if not odds.empty:
        odds["detector"] = odds["detector_id"].map(format_detector_label)
        odds["market_state"] = odds["state_label"].map(format_state_label)
        cols = [
            "detector",
            "market_state",
            "score_bucket",
            "samples",
            "long_win_rate_pct",
            "short_win_rate_pct",
            "avg_fwd_ret_pct",
            "avg_long_mfe_pct",
            "avg_long_mae_pct",
            "avg_short_mfe_pct",
            "avg_short_mae_pct",
            "avg_orderflow_score",
        ]
        odds = odds[[c for c in cols if c in odds.columns]]
    return odds


def main() -> None:
    st.set_page_config(page_title="OrderFlow Research (TradingView)", layout="wide")
    st.title("Low-Float Order Flow & Market State Research")

    root_path = Path.cwd()
    cfg = load_config(project_root=root_path)
    manifest = DownloadManifest(cfg.storage.manifest_db_path)

    mtime_token = _processed_mtime_token(cfg.storage.processed_dir)
    all_segments = _load_segments_cached(str(root_path), mtime_token)

    tab_compare, tab_odds, tab_budget = st.tabs(
        ["Compare Stocks (TradingView)", "Long / Short Odds Matrix", "Screener & Credit Budget"]
    )

    with tab_compare:
        if all_segments.empty:
            st.info(
                "No analyzed stock-days found yet. Run `orderflow screen`, `orderflow ingest --execute`, and `orderflow analyze` first."
            )
        else:
            pairs = sorted(
                {(r.symbol, r.trade_date) for r in all_segments[["symbol", "trade_date"]].drop_duplicates().itertuples()}
            )
            detectors = sorted(all_segments["detector_id"].unique().tolist())
            methods = sorted({m for m, _ in (_split_detector_id(d) for d in detectors)})
            bars_avail = sorted(
                {b for _, b in (_split_detector_id(d) for d in detectors)},
                key=_bar_sort_key,
            )

            m_col, b_col = st.columns(2)
            default_method = methods.index("rule") if "rule" in methods else 0
            selected_method = m_col.selectbox(
                "State Method",
                methods,
                index=default_method,
                format_func=format_method_label,
            )
            default_bar = bars_avail.index("1m") if "1m" in bars_avail else 0
            selected_bar = b_col.selectbox(
                "Bar Interval",
                bars_avail,
                index=default_bar,
                format_func=format_bar_label,
            )
            candidate_detector = f"{selected_method}_{selected_bar}"
            selected_detector = candidate_detector if candidate_detector in detectors else detectors[0]
            st.caption("TradingView Lightweight Charts: scroll to zoom, drag to pan, drag pane dividers to resize, double-click axis to auto-fit.")

            col_a, col_b = st.columns(2)
            for idx, col in enumerate((col_a, col_b)):
                with col:
                    default_ix = min(idx, len(pairs) - 1)
                    choice = st.selectbox(
                        f"Stock-Day #{idx + 1}",
                        pairs,
                        index=default_ix,
                        format_func=lambda p: f"{p[0]} ({p[1]})",
                        key=f"pair_{idx}",
                    )
                    sym, dt = choice
                    sub = all_segments[
                        (all_segments["symbol"] == sym)
                        & (all_segments["trade_date"] == dt)
                        & (all_segments["detector_id"] == selected_detector)
                    ]
                    if not sub.empty:
                        chart_title = f"{sym} {dt} · {format_detector_label(selected_detector)}"
                        components.html(render_intraday_tv_html(sub, chart_title, height=680), height=690)
                    daily_df = _load_daily_cached(str(root_path), sym)
                    if daily_df is not None and not daily_df.empty:
                        components.html(render_daily_tv_html(daily_df, sym, dt, height=400), height=410)
                    else:
                        st.caption(f"No cached daily chart for {sym}. Run `orderflow daily --symbol {sym} --date {dt}`.")

    with tab_odds:
        if all_segments.empty:
            st.info("Analyze at least one stock-day to compute Long/Short state odds.")
        else:
            c1, c2, c3 = st.columns(3)
            horizon = c1.selectbox("Forward Horizon (sec)", cfg.research.forward_horizons_sec, index=1)
            target_pct = c2.number_input("Target MFE %", min_value=0.5, max_value=100.0, value=float(cfg.research.target_move_pct))
            stop_pct = c3.number_input("Max Adverse MAE Stop %", min_value=0.5, max_value=50.0, value=float(cfg.research.stop_move_pct))

            odds_df = _compute_odds_cached(str(root_path), mtime_token, int(horizon), float(target_pct), float(stop_pct))
            if odds_df.empty:
                st.warning("Not enough bars with complete forward windows for the selected horizon.")
            else:
                st.dataframe(odds_df, use_container_width=True)

    with tab_budget:
        spent = manifest.total_spent_usd()
        cap = cfg.databento.budget.max_total_spend_usd
        st.metric("Databento Spend Used", f"${spent:.4f}", f"Cap: ${cap:.2f}")
        downloads = manifest.list_downloads()
        if downloads:
            st.subheader("Local Cached Symbol-Days (Never Re-Downloaded)")
            st.dataframe(pd.DataFrame(downloads), use_container_width=True)
        cand_path = cfg.storage.processed_dir / "candidates.csv"
        if cand_path.exists():
            st.subheader("Latest Screened Gapper Candidates")
            st.dataframe(pd.read_csv(cand_path), use_container_width=True)


if __name__ == "__main__":
    main()
