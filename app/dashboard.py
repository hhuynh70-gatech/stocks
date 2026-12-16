"""Stage 1 Streamlit Research Dashboard: Daily Charts, Market States, Order Flow & Odds."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from orderflow.config import load_config
from orderflow.data import DailyChartRepository, DownloadManifest
from orderflow.research import ResearchPipeline, compute_odds_table

STATE_COLORS = {
    "uptrending": "rgba(34, 197, 94, 0.14)",
    "downtrending": "rgba(239, 68, 68, 0.14)",
    "consolidating": "rgba(234, 179, 8, 0.14)",
    "parabolic_spike": "rgba(168, 85, 247, 0.20)",
    "regime_0": "rgba(239, 68, 68, 0.12)",
    "regime_1": "rgba(234, 179, 8, 0.12)",
    "regime_2": "rgba(59, 130, 246, 0.12)",
    "regime_3": "rgba(34, 197, 94, 0.12)",
}


def render_intraday_chart(seg_df: pd.DataFrame, title: str) -> go.Figure:
    df = seg_df.sort_values("start_ns").copy()
    df["dt"] = pd.to_datetime(df["start_ns"], unit="ns", utc=True).dt.tz_convert("America/New_York")

    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.05,
        row_heights=[0.55, 0.25, 0.20],
        subplot_titles=(title, "Order Flow Score (-100 to +100)", "Cumulative Volume Delta (CVD)"),
    )
    fig.add_trace(
        go.Candlestick(
            x=df["dt"],
            open=df["open_price"],
            high=df["high_price"],
            low=df["low_price"],
            close=df["close_price"],
            name="Price",
        ),
        row=1,
        col=1,
    )

    # Shade contiguous state segments
    for _, row in df.iterrows():
        color = STATE_COLORS.get(str(row["state_label"]), "rgba(148, 163, 184, 0.10)")
        fig.add_vrect(
            x0=row["dt"],
            x1=pd.to_datetime(row["end_ns"], unit="ns", utc=True).tz_convert("America/New_York"),
            fillcolor=color,
            layer="below",
            line_width=0,
            row=1,
            col=1,
        )

    bar_colors = ["#22c55e" if v >= 0 else "#ef4444" for v in df["orderflow_score"]]
    fig.add_trace(
        go.Bar(x=df["dt"], y=df["orderflow_score"], marker_color=bar_colors, name="OF Score"),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scatter(x=df["dt"], y=df["cvd"], mode="lines", name="CVD", line=dict(color="#38bdf8")),
        row=3,
        col=1,
    )
    fig.update_layout(height=700, xaxis_rangeslider_visible=False, template="plotly_dark", showlegend=False)
    return fig


def render_daily_chart(daily_df: pd.DataFrame, symbol: str, highlight_date: str) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.06)
    fig.add_trace(
        go.Candlestick(
            x=daily_df["trade_date"],
            open=daily_df["open"],
            high=daily_df["high"],
            low=daily_df["low"],
            close=daily_df["close"],
            name=symbol,
        ),
        row=1,
        col=1,
    )
    if "sma_20" in daily_df.columns:
        fig.add_trace(
            go.Scatter(x=daily_df["trade_date"], y=daily_df["sma_20"], name="SMA20", line=dict(color="#f59e0b", width=1.5)),
            row=1,
            col=1,
        )
    fig.add_trace(
        go.Bar(x=daily_df["trade_date"], y=daily_df["volume"], name="Volume", marker_color="#64748b"),
        row=2,
        col=1,
    )
    fig.add_vline(x=highlight_date, line_dash="dash", line_color="#a855f7")
    fig.update_layout(height=420, xaxis_rangeslider_visible=False, template="plotly_dark", title=f"{symbol} Daily Context")
    return fig


def main() -> None:
    st.set_page_config(page_title="OrderFlow Research (Stage 1)", layout="wide")
    st.title("Low-Float Order Flow & Market State Research")

    cfg = load_config(project_root=Path.cwd())
    pipeline = ResearchPipeline(cfg)
    daily_repo = DailyChartRepository(cfg)
    manifest = DownloadManifest(cfg.storage.manifest_db_path)

    all_segments = pipeline.load_all_processed_segments()

    tab_compare, tab_odds, tab_budget = st.tabs(
        ["Compare Stocks (Daily + Intraday)", "Long / Short Odds Matrix", "Screener & Credit Budget"]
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
            selected_detector = st.selectbox("Detector / Timeframe", detectors, index=0)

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
                        st.plotly_chart(render_intraday_chart(sub, f"{sym} {dt} [{selected_detector}]"), use_container_width=True)
                    daily_df = daily_repo.load_cached(sym)
                    if daily_df is not None and not daily_df.empty:
                        st.plotly_chart(render_daily_chart(daily_df, sym, dt), use_container_width=True)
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

            odds_df = compute_odds_table(all_segments, horizon_sec=int(horizon), target_pct=float(target_pct), stop_pct=float(stop_pct))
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
