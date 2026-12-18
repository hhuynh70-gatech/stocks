"""TradingView Lightweight Charts v5 builders for Streamlit research dashboard."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

STATIC_JS_PATH = Path(__file__).resolve().parent / "static" / "lightweight-charts.standalone.production.js"

STATE_BG_COLORS = {
    "uptrending": "rgba(34, 197, 94, 0.16)",
    "downtrending": "rgba(239, 68, 68, 0.16)",
    "consolidating": "rgba(234, 179, 8, 0.14)",
    "parabolic_spike": "rgba(168, 85, 247, 0.22)",
    "bull_tape_surge": "rgba(34, 197, 94, 0.18)",
    "bear_tape_flush": "rgba(239, 68, 68, 0.18)",
    "chop_absorption": "rgba(245, 158, 11, 0.16)",
    "quiet_consolidation": "rgba(148, 163, 184, 0.10)",
    "regime_0": "rgba(239, 68, 68, 0.14)",
    "regime_1": "rgba(234, 179, 8, 0.14)",
    "regime_2": "rgba(59, 130, 246, 0.14)",
    "regime_3": "rgba(34, 197, 94, 0.14)",
}

STATE_SOLID_COLORS = {
    "uptrending": "#22c55e",
    "downtrending": "#ef4444",
    "consolidating": "#eab308",
    "parabolic_spike": "#a855f7",
    "bull_tape_surge": "#22c55e",
    "bear_tape_flush": "#ef4444",
    "chop_absorption": "#f59e0b",
    "quiet_consolidation": "#94a3b8",
    "regime_0": "#ef4444",
    "regime_1": "#eab308",
    "regime_2": "#3b82f6",
    "regime_3": "#22c55e",
}

STATE_DISPLAY_NAMES = {
    "uptrending": "Uptrending",
    "downtrending": "Downtrending",
    "consolidating": "Consolidating",
    "parabolic_spike": "Parabolic Spike",
    "bull_tape_surge": "HMM: Bull Tape Surge",
    "bear_tape_flush": "HMM: Bear Tape Flush",
    "chop_absorption": "HMM: High-Speed Chop / Absorption",
    "quiet_consolidation": "HMM: Quiet Consolidation",
    "regime_0": "ML Cluster 1",
    "regime_1": "ML Cluster 2",
    "regime_2": "ML Cluster 3",
    "regime_3": "ML Cluster 4",
}


def format_state_label(state_label: str) -> str:
    return STATE_DISPLAY_NAMES.get(state_label, state_label.replace("_", " ").title())


@lru_cache(maxsize=1)
def load_lightweight_charts_js() -> str:
    if STATIC_JS_PATH.exists():
        return STATIC_JS_PATH.read_text(encoding="utf-8")
    raise FileNotFoundError(
        f"TradingView Lightweight Charts bundle missing at {STATIC_JS_PATH}."
    )


def _et_display_timestamps(start_ns: pd.Series) -> list[int]:
    """Convert UTC epoch ns to ET-shifted UNIX seconds so TV axes display Eastern Time."""
    dt_et = pd.to_datetime(start_ns, unit="ns", utc=True).dt.tz_convert("America/New_York")
    # Shift by local ET offset so TradingView's UTC renderer prints wall-clock ET hours
    raw_sec = (start_ns.astype("int64") // 1_000_000_000).tolist()
    offsets = [int(ts.utcoffset().total_seconds()) for ts in dt_et]
    shifted: list[int] = []
    prev = -1
    for sec, off in zip(raw_sec, offsets):
        val = sec + off
        if val <= prev:
            val = prev + 1
        shifted.append(val)
        prev = val
    return shifted


def prepare_intraday_tv_payload(seg_df: pd.DataFrame) -> dict[str, Any]:
    """Serialize intraday OHLC, Volume, Order Flow Score, CVD & State data for Lightweight Charts."""
    df = seg_df.sort_values("start_ns").reset_index(drop=True)
    times = _et_display_timestamps(df["start_ns"])

    candles: list[dict[str, Any]] = []
    volumes: list[dict[str, Any]] = []
    of_scores: list[dict[str, Any]] = []
    cvd_line: list[dict[str, Any]] = []
    state_bg: list[dict[str, Any]] = []
    meta: dict[int, dict[str, Any]] = {}
    legend_states: list[dict[str, str]] = []
    seen_states: set[str] = set()

    for t, row in zip(times, df.itertuples(index=False)):
        o = float(row.open_price)
        h = float(row.high_price)
        lo = float(row.low_price)
        c = float(row.close_price)
        vol = int(row.volume)
        buy_v = int(row.buy_volume)
        sell_v = int(row.sell_volume)
        trades = int(row.trade_count)
        score = float(row.orderflow_score)
        cvd_val = float(row.cvd)
        raw_state = str(row.state_label)
        state_name = format_state_label(raw_state)

        candles.append({"time": t, "open": o, "high": h, "low": lo, "close": c})
        volumes.append(
            {
                "time": t,
                "value": vol,
                "color": "rgba(34, 197, 94, 0.72)" if buy_v >= sell_v else "rgba(239, 68, 68, 0.72)",
            }
        )
        of_scores.append(
            {
                "time": t,
                "value": round(score, 2),
                "color": "rgba(34, 197, 94, 0.85)" if score >= 0 else "rgba(239, 68, 68, 0.85)",
            }
        )
        cvd_line.append({"time": t, "value": round(cvd_val, 2)})
        state_bg.append(
            {
                "time": t,
                "value": 1,
                "color": STATE_BG_COLORS.get(raw_state, "rgba(148, 163, 184, 0.12)"),
            }
        )

        if raw_state not in seen_states:
            seen_states.add(raw_state)
            legend_states.append(
                {
                    "label": state_name,
                    "color": STATE_SOLID_COLORS.get(raw_state, "#94a3b8"),
                }
            )

        meta[t] = {
            "o": o,
            "h": h,
            "l": lo,
            "c": c,
            "vol": vol,
            "buy": buy_v,
            "sell": sell_v,
            "trades": trades,
            "score": round(score, 2),
            "cvd": round(cvd_val, 0),
            "state": state_name,
            "stateColor": STATE_SOLID_COLORS.get(raw_state, "#94a3b8"),
        }

    return {
        "candles": candles,
        "volumes": volumes,
        "ofScores": of_scores,
        "cvd": cvd_line,
        "stateBg": state_bg,
        "meta": meta,
        "legendStates": legend_states,
    }


def prepare_daily_tv_payload(daily_df: pd.DataFrame, highlight_date: str) -> dict[str, Any]:
    """Serialize daily OHLC, SMA20, Volume & highlight marker for Lightweight Charts."""
    df = daily_df.sort_values("trade_date").drop_duplicates(subset=["trade_date"]).reset_index(drop=True)
    candles: list[dict[str, Any]] = []
    volumes: list[dict[str, Any]] = []
    sma20: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    meta: dict[str, dict[str, Any]] = {}

    for row in df.itertuples(index=False):
        dt = str(row.trade_date)
        o = float(row.open)
        h = float(row.high)
        lo = float(row.low)
        c = float(row.close)
        vol = int(row.volume)
        gap = float(row.gap_pct) if hasattr(row, "gap_pct") and pd.notna(row.gap_pct) else 0.0
        day_ret = float(row.day_return_pct) if hasattr(row, "day_return_pct") and pd.notna(row.day_return_pct) else 0.0
        sma_val = float(row.sma_20) if hasattr(row, "sma_20") and pd.notna(row.sma_20) else None

        candles.append({"time": dt, "open": o, "high": h, "low": lo, "close": c})
        volumes.append(
            {
                "time": dt,
                "value": vol,
                "color": "rgba(34, 197, 94, 0.72)" if c >= o else "rgba(239, 68, 68, 0.72)",
            }
        )
        if sma_val is not None:
            sma20.append({"time": dt, "value": round(sma_val, 4)})
        if dt == highlight_date:
            markers.append(
                {
                    "time": dt,
                    "position": "aboveBar",
                    "color": "#a855f7",
                    "shape": "arrowDown",
                    "text": "Gap Day",
                }
            )
        meta[dt] = {
            "o": o,
            "h": h,
            "l": lo,
            "c": c,
            "vol": vol,
            "gap": round(gap, 2),
            "day": round(day_ret, 2),
            "sma20": round(sma_val, 4) if sma_val is not None else None,
        }

    return {
        "candles": candles,
        "volumes": volumes,
        "sma20": sma20,
        "markers": markers,
        "meta": meta,
    }


def render_intraday_tv_html(seg_df: pd.DataFrame, title: str, height: int = 700) -> str:
    """Build standalone HTML embedding a 4-pane TradingView Lightweight Chart."""
    payload = prepare_intraday_tv_payload(seg_df)
    lwc_js = load_lightweight_charts_js()
    data_json = json.dumps(payload)
    title_json = json.dumps(title)

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  html, body {{
    margin: 0; padding: 0; background: #0e1117; color: #e2e8f0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    overflow: hidden;
  }}
  .wrap {{ position: relative; width: 100%; height: {height}px; border: 1px solid #1e293b; border-radius: 8px; overflow: hidden; }}
  .hud {{
    position: absolute; top: 8px; left: 10px; z-index: 10; pointer-events: none;
    background: rgba(15, 23, 42, 0.82); border: 1px solid rgba(51, 65, 85, 0.7);
    border-radius: 6px; padding: 6px 10px; font-size: 12px; line-height: 1.45;
    backdrop-filter: blur(4px); max-width: calc(100% - 80px);
  }}
  .hud-title {{ font-weight: 600; color: #f8fafc; margin-bottom: 2px; }}
  .hud-row {{ color: #cbd5e1; font-variant-numeric: tabular-nums; }}
  .states-bar {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 3px; font-size: 11px; color: #94a3b8; }}
  .state-dot {{ display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; vertical-align: middle; }}
  #chart {{ width: 100%; height: 100%; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hud">
    <div class="hud-title" id="hud-title"></div>
    <div class="hud-row" id="hud-ohlc">Hover chart for OHLCV, Order Flow Score &amp; State</div>
    <div class="hud-row" id="hud-flow"></div>
    <div class="states-bar" id="states-bar"></div>
  </div>
  <div id="chart"></div>
</div>
<script>{lwc_js}</script>
<script>
  const payload = {data_json};
  const chartTitle = {title_json};
  document.getElementById('hud-title').textContent = chartTitle;

  const statesBar = document.getElementById('states-bar');
  for (const st of payload.legendStates) {{
    const span = document.createElement('span');
    span.innerHTML = `<span class="state-dot" style="background:${{st.color}}"></span>${{st.label}}`;
    statesBar.appendChild(span);
  }}

  const container = document.getElementById('chart');
  const chart = LightweightCharts.createChart(container, {{
    width: container.clientWidth,
    height: {height},
    layout: {{
      background: {{ type: LightweightCharts.ColorType.Solid, color: '#0e1117' }},
      textColor: '#cbd5e1',
      panes: {{
        separatorColor: '#334155',
        separatorHoverColor: '#64748b',
        enableResize: true,
      }},
    }},
    grid: {{
      vertLines: {{ color: 'rgba(51, 65, 85, 0.35)' }},
      horzLines: {{ color: 'rgba(51, 65, 85, 0.35)' }},
    }},
    crosshair: {{
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: {{ color: 'rgba(203, 213, 225, 0.6)', width: 1, style: LightweightCharts.LineStyle.Dotted, labelBackgroundColor: '#334155' }},
      horzLine: {{ color: 'rgba(203, 213, 225, 0.6)', width: 1, style: LightweightCharts.LineStyle.Dotted, labelBackgroundColor: '#334155' }},
    }},
    timeScale: {{
      timeVisible: true,
      secondsVisible: true,
      borderColor: '#334155',
    }},
    rightPriceScale: {{ borderColor: '#334155' }},
  }});

  // Pane 0: State shading background + Price candlesticks
  const bgSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
    priceScaleId: 'state_bg',
    lastValueVisible: false,
    priceLineVisible: false,
    base: 0,
  }}, 0);
  bgSeries.priceScale().applyOptions({{ scaleMargins: {{ top: 0, bottom: 0 }}, visible: false }});
  bgSeries.setData(payload.stateBg);

  const candleSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {{
    upColor: '#22c55e',
    downColor: '#ef4444',
    borderVisible: false,
    wickUpColor: '#22c55e',
    wickDownColor: '#ef4444',
  }}, 0);
  candleSeries.setData(payload.candles);

  // Pane 1: Volume
  const volSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
    priceFormat: {{ type: 'volume' }},
    priceLineVisible: false,
  }}, 1);
  volSeries.setData(payload.volumes);

  // Pane 2: Order Flow Score (-100..+100)
  const ofSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
    priceLineVisible: false,
  }}, 2);
  ofSeries.setData(payload.ofScores);

  // Pane 3: Cumulative Volume Delta (CVD)
  const cvdSeries = chart.addSeries(LightweightCharts.LineSeries, {{
    color: '#38bdf8',
    lineWidth: 2,
    priceLineVisible: false,
  }}, 3);
  cvdSeries.setData(payload.cvd);

  const panes = chart.panes();
  if (panes.length >= 4) {{
    panes[0].setStretchFactor(3.0);
    panes[1].setStretchFactor(1.0);
    panes[2].setStretchFactor(1.1);
    panes[3].setStretchFactor(1.1);
  }}
  chart.timeScale().fitContent();

  function formatTimeET(sec) {{
    const d = new Date(sec * 1000);
    return d.toISOString().slice(11, 19) + ' ET';
  }}

  function updateHud(t) {{
    const m = payload.meta[t];
    if (!m) return;
    document.getElementById('hud-ohlc').innerHTML =
      `<b>${{formatTimeET(t)}}</b> &nbsp; O: ${{m.o.toFixed(4)}} &nbsp; H: ${{m.h.toFixed(4)}} &nbsp; L: ${{m.l.toFixed(4)}} &nbsp; C: ${{m.c.toFixed(4)}} &nbsp; | &nbsp; <b>Vol:</b> ${{m.vol.toLocaleString()}} <span style="color:#94a3b8">(Buy ${{m.buy.toLocaleString()}} / Sell ${{m.sell.toLocaleString()}})</span>`;
    const scoreColor = m.score >= 0 ? '#4ade80' : '#f87171';
    document.getElementById('hud-flow').innerHTML =
      `State: <b style="color:${{m.stateColor}}">${{m.state}}</b> &nbsp; | &nbsp; OF Score: <b style="color:${{scoreColor}}">${{m.score >= 0 ? '+' : ''}}${{m.score.toFixed(2)}}</b> &nbsp; | &nbsp; CVD: <b>${{m.cvd.toLocaleString()}}</b> &nbsp; | &nbsp; Trades: ${{m.trades.toLocaleString()}}`;
  }}

  if (payload.candles.length > 0) {{
    updateHud(payload.candles[payload.candles.length - 1].time);
  }}

  chart.subscribeCrosshairMove((param) => {{
    if (param.time !== undefined && payload.meta[param.time]) {{
      updateHud(param.time);
    }} else if (payload.candles.length > 0) {{
      updateHud(payload.candles[payload.candles.length - 1].time);
    }}
  }});

  new ResizeObserver(() => {{
    chart.applyOptions({{ width: container.clientWidth }});
  }}).observe(container);
</script>
</body>
</html>"""


def render_daily_tv_html(daily_df: pd.DataFrame, symbol: str, highlight_date: str, height: int = 420) -> str:
    """Build standalone HTML embedding a 2-pane TradingView Daily Candlestick + Volume chart."""
    payload = prepare_daily_tv_payload(daily_df, highlight_date)
    lwc_js = load_lightweight_charts_js()
    data_json = json.dumps(payload)
    title_json = json.dumps(f"{symbol} Daily Context (SMA20 + Volume)")

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  html, body {{
    margin: 0; padding: 0; background: #0e1117; color: #e2e8f0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    overflow: hidden;
  }}
  .wrap {{ position: relative; width: 100%; height: {height}px; border: 1px solid #1e293b; border-radius: 8px; overflow: hidden; }}
  .hud {{
    position: absolute; top: 8px; left: 10px; z-index: 10; pointer-events: none;
    background: rgba(15, 23, 42, 0.82); border: 1px solid rgba(51, 65, 85, 0.7);
    border-radius: 6px; padding: 6px 10px; font-size: 12px; line-height: 1.45;
    backdrop-filter: blur(4px); max-width: calc(100% - 80px);
  }}
  .hud-title {{ font-weight: 600; color: #f8fafc; margin-bottom: 2px; }}
  .hud-row {{ color: #cbd5e1; font-variant-numeric: tabular-nums; }}
  #chart {{ width: 100%; height: 100%; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hud">
    <div class="hud-title" id="hud-title"></div>
    <div class="hud-row" id="hud-ohlc">Hover chart for Daily OHLCV &amp; Gap %</div>
  </div>
  <div id="chart"></div>
</div>
<script>{lwc_js}</script>
<script>
  const payload = {data_json};
  document.getElementById('hud-title').textContent = {title_json};

  const container = document.getElementById('chart');
  const chart = LightweightCharts.createChart(container, {{
    width: container.clientWidth,
    height: {height},
    layout: {{
      background: {{ type: LightweightCharts.ColorType.Solid, color: '#0e1117' }},
      textColor: '#cbd5e1',
      panes: {{
        separatorColor: '#334155',
        separatorHoverColor: '#64748b',
        enableResize: true,
      }},
    }},
    grid: {{
      vertLines: {{ color: 'rgba(51, 65, 85, 0.35)' }},
      horzLines: {{ color: 'rgba(51, 65, 85, 0.35)' }},
    }},
    crosshair: {{
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: {{ color: 'rgba(203, 213, 225, 0.6)', width: 1, style: LightweightCharts.LineStyle.Dotted, labelBackgroundColor: '#334155' }},
      horzLine: {{ color: 'rgba(203, 213, 225, 0.6)', width: 1, style: LightweightCharts.LineStyle.Dotted, labelBackgroundColor: '#334155' }},
    }},
    timeScale: {{ borderColor: '#334155' }},
    rightPriceScale: {{ borderColor: '#334155' }},
  }});

  const candleSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {{
    upColor: '#22c55e',
    downColor: '#ef4444',
    borderVisible: false,
    wickUpColor: '#22c55e',
    wickDownColor: '#ef4444',
  }}, 0);
  candleSeries.setData(payload.candles);
  if (payload.markers.length > 0) {{
    LightweightCharts.createSeriesMarkers(candleSeries, payload.markers);
  }}

  if (payload.sma20.length > 0) {{
    const smaSeries = chart.addSeries(LightweightCharts.LineSeries, {{
      color: '#f59e0b',
      lineWidth: 1.5,
      priceLineVisible: false,
    }}, 0);
    smaSeries.setData(payload.sma20);
  }}

  const volSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
    priceFormat: {{ type: 'volume' }},
    priceLineVisible: false,
  }}, 1);
  volSeries.setData(payload.volumes);

  const panes = chart.panes();
  if (panes.length >= 2) {{
    panes[0].setStretchFactor(2.6);
    panes[1].setStretchFactor(1.0);
  }}
  chart.timeScale().fitContent();

  function updateHud(dt) {{
    const m = payload.meta[dt];
    if (!m) return;
    const smaStr = m.sma20 !== null ? ` &nbsp; | &nbsp; <span style="color:#f59e0b">SMA20: ${{m.sma20.toFixed(4)}}</span>` : '';
    document.getElementById('hud-ohlc').innerHTML =
      `<b>${{dt}}</b> &nbsp; O: ${{m.o.toFixed(4)}} &nbsp; H: ${{m.h.toFixed(4)}} &nbsp; L: ${{m.l.toFixed(4)}} &nbsp; C: ${{m.c.toFixed(4)}} &nbsp; | &nbsp; <b>Vol:</b> ${{m.vol.toLocaleString()}} &nbsp; | &nbsp; Gap: ${{m.gap >= 0 ? '+' : ''}}${{m.gap.toFixed(1)}}% &nbsp; | &nbsp; Day: ${{m.day >= 0 ? '+' : ''}}${{m.day.toFixed(1)}}%${{smaStr}}`;
  }}

  if (payload.candles.length > 0) {{
    updateHud(payload.candles[payload.candles.length - 1].time);
  }}

  chart.subscribeCrosshairMove((param) => {{
    if (param.time !== undefined && payload.meta[param.time]) {{
      updateHud(param.time);
    }} else if (payload.candles.length > 0) {{
      updateHud(payload.candles[payload.candles.length - 1].time);
    }}
  }});

  new ResizeObserver(() => {{
    chart.applyOptions({{ width: container.clientWidth }});
  }}).observe(container);
</script>
</body>
</html>"""
