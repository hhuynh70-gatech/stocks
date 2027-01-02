# Feature Tracker

Track Stage 1/2 capabilities across the Order Flow & Market State Research Platform.
Update this file whenever a feature is added, completed, or reprioritized.

---

## Completed Features

- [x] **Project Config & Guardrails** — Pydantic settings (`config/settings.yaml`, `config/states.yaml`), masked `orderflow status` secret/spend/QuestDB check.
- [x] **Hybrid Low-Float Gapper Screener** — `orderflow screen` using Alpaca historical data + free float tiers (`src/orderflow/data/screener.py`).
- [x] **Databento 6-Venue `tbbo` Ingestion & Budget Safety** — Merged lit venues (`ARCX.PILLAR`, `EDGX.PITCH`, `XNAS.ITCH`, `BATS.PITCH`, `MEMX.MEMOIR`, `XNYS.PILLAR`), SQLite manifest dedup (`data/manifest.sqlite`), dry-run cost estimator, and spend caps.
- [x] **Multi-Timeframe Bar Builders** — `10s`, `1m`, `5m`, `15m`, volume bars, and tick bars from nanosecond `tbbo` ticks (`src/orderflow/features/bars.py`).
- [x] **Causal Order Flow Features & Score** — CVD, delta ratio, aggression/sweep imbalance, tape velocity z-score, composite Order Flow Score (`-100` to `+100`), `speed_rel`, `signed_tape_speed`, `tape_acceleration`, `flow_trend`, `price_trend_pct`, `effort_vs_result` (`src/orderflow/features/orderflow.py`).
- [x] **Rule-Based State Detector (Causal)** — `uptrending`, `downtrending`, `consolidating`, and `parabolic_spike` (`src/orderflow/states/rules.py`).
- [x] **Forward Long/Short MFE/MAE Odds Engine** — Evaluates forward outcomes per detected state (`src/orderflow/research/odds.py`).
- [x] **Daily Multi-Day Chart Cache** — `orderflow daily` cached parquet charts.
- [x] **QuestDB ILP Loader** — `orderflow load-questdb` for ticks and state segments (`src/orderflow/storage/questdb_loader.py`).
- [x] **Streamlit Dashboard with TradingView Lightweight Charts v5** — Interactive OHLC, volume, Order Flow Score, CVD, and state background overlays (`app/dashboard.py`, `app/tv_charts.py`).
- [x] **Automated Premarket Scanner (4:17 PM ET)** — `orderflow scan-premarket` using Alpaca historical SIP `30m` bars (`04:00–09:30 ET`, no daily prefilter), `yfinance` -> Massive batch -> SEC EDGAR float fallback, DST-offset delay-proof GitHub Actions cron (`.github/workflows/premarket_scan.yml`) with `concurrency:` guard.
- [x] **Append-Only Google Sheets Sync** — Deduplicates by `(trade_date, symbol)` and appends new rows at the bottom with zero `ws.clear()` / full rewrites, narrow `WorksheetNotFound` handling, and holiday empty-scan skipping (`src/orderflow/storage/sheets.py`, `src/orderflow/cli.py`).
- [x] **Unit Test Suite** — `29` passing tests (`tests/`) + `ruff` lint (`py39`).

---

## Incomplete / Planned Features

### UI & Labeling (Supervised Learning Prep)
- [ ] **Replace Streamlit with FastAPI + TradingView Lightweight Charts v5 Web App** — Serve `app/tv_charts.py`'s existing TradingView v5 bundle directly from a lightweight FastAPI + HTML/JS shell (enabling smooth real-time tick replay and two-way chart click events without Streamlit iframe/rerun limits), then remove `app/dashboard.py`, `streamlit`, and unused `plotly` from `pyproject.toml`.
- [ ] **Click-to-Label Candle / Region Pattern Annotations** — Use TradingView `subscribeClick` to mark single candles or start/end regions tied to `docs/patterns.md` patterns (both positive setups **and** negative failure cases), persisted outside `data/processed/` (e.g., `data/annotations/pattern_labels.jsonl` or SQLite) with nanosecond `start_ns`/`end_ns`, `symbol`, `trade_date`, `bar_kind`, `pattern_name`, `label`, and `notes`. Split supervised train/test sets strictly by `trade_date` / symbol-day (never randomly by candle).

### Replay & Live-Feel Simulation
- [ ] **Tick-Level Replay Simulator & Paper Trading** — Replay cached `tbbo` ticks (`data/parquet/ticks/`) chronologically (`0.5x` / `1x` / `5x` / `20x`, pause, step, jump) to watch in **real time how implemented order flow indicators (`orderflow_score`, CVD, delta, sweeps, tape speed) evolve as trades print**, alongside live BBO quote, scrolling Time & Sales tape, and simulated paper trading (fills against `ask_px` / `bid_px` with configurable latency, fees, and limit-fill realism — strictly causal, zero look-ahead).
- [ ] **Headless Event-Driven Replay Backtester** — Run automated strategies against the same tick stream and simulated broker (`submit_order`, `cancel_order`, positions, realized/unrealized P&L, CSV fill log) with an adapter path to Alpaca Paper Trading.

### Anti-Look-Ahead / Model Integrity
- [ ] **Unsupervised Order Flow Clusters (Sticky Gaussian HMM)** — Prototype exists in `src/orderflow/states/unsupervised.py` (`bull_tape_surge`, `bear_tape_flush`, `chop_absorption`, `quiet_consolidation`), **incomplete** until:
  - **Training set vs. test set split is decided** (strictly out-of-sample; never fit on the day being evaluated).
  - Scaler (`means` / `stds`), HMM parameters (`fit()`), and semantic label mapping are fit strictly on the **training set**.
  - Causal/replay/live inference uses **forward-only filtering** (`alpha[t]`, `argmax(alpha[t])`) instead of Viterbi backtracking (`predict_viterbi`).
  - Viterbi / in-sample HMM stays labeled as exploratory/offline only.

### Pattern Detectors & Odds Evaluation (`docs/patterns.md`)
- [ ] **`cvd_pattern`** — Bullish CVD support divergence detector + forward odds evaluation.
- [ ] **`at_15`** — 15m OHLC support bounce in skippy tape evaluated at `1.25 R/R` (`4%–5%` target).
- [ ] **Consolidation Breakout + Box-Top Retest** — Rising CVD coil, breakout above `box_high`, hold/retest with elevated CVD, plus failure-case invalidation rules (`AUUD` `10:05–10:45 ET`: leaking CVD + tiny red candles pinned under declining `SMA9`).
- [ ] **`chop_absorption` Short-Cover Hypothesis** — Conditional forward Long odds by time-of-day, prior drawdown from intraday high, and CVD slope / sweep imbalance (re-tested once causal HMM is ready).

### Data, Scanner & Operational Improvements
- [ ] **Repeat Premarket Spiker Tracker (Mean & Median Spike %)** — Aggregate historical `premarket_scans` by `symbol` to identify repeat spikers and report spike count, spike dates, **average (`mean`)** `premarket_gain_pct`, and **median** `premarket_gain_pct` of each spike (e.g., as a CLI report, summary sheet tab, or dashboard table).
- [ ] **Optional Price / Warrant Filter in Premarket Scan** — Optionally exclude sub-penny / 5-letter warrant tickers (e.g., `ANGHW`, `VGASW`, `DAVEW`, `HCAI`).
- [ ] **Float Cache Sheet Tab** — Optional `float_cache` tab (7–30 day TTL) if `yfinance` rate-limits CI on repeat runners.
- [ ] **GitHub Actions Node 24 Action Versions** — Upgrade `actions/checkout`, `setup-python`, and `upload-artifact` off Node 20 deprecation warnings.
- [ ] **Optional Security / Hygiene Follow-Ups** — Rotate `MASSIVE_API_KEY` (printed once in an early sandboxed traceback), remove unused `FMP_API_KEY` from Codespaces secrets, set real `SEC_USER_AGENT` contact email in Actions secrets.
- [ ] **Backfill & Expand Databento Runner Library** — Backfill more premarket scan dates via `workflow_dispatch` and ingest high-priority runners (dry-run cost check first).
