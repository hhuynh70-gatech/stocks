# Project Status & Session Handoff

- **Last Updated:** `2027-01-01`
- **Branch / Commit:** `main` (workflow schedule fix + `2026-12-31` backfill)
- **Stage:** Stage 1 (Research & Automated Premarket Scanner)

## Recent Changes
- **`2027-01-01` — Premarket Scanner Cron Delay Fix & `2026-12-31` Backfill:**
  - Root cause for missing `2026-12-31` data: GitHub Actions delivered both top-of-the-hour crons (`0 22`, `0 23`) ~4.5 hours late (`9:23 PM` and `10:29 PM EST`), tripping the strict `HOUR_ET != "18"` DST guard so both runs skipped scanning while exiting `0` (runs `53075452062`, `53082357274`).
  - Backfilled `2026-12-31` via `workflow_dispatch` run **`53138405872`** (`success`, `1m35s`, `25` rows: `24` `alpaca_sip+yfinance`, `1` `alpaca_sip+edgar` for `VGASW`; `51` total rows in `premarket_scans`).
  - Updated `.github/workflows/premarket_scan.yml`: moved crons off `:00` to `17 20 * * 1-5` (EDT) / `17 21 * * 1-5` (EST) (~4:17 PM ET), replaced `HOUR_ET == 18` with a delay-proof ET UTC-offset guard (`TZ="America/New_York" date +%z`: `-0400` runs `17 20`, `-0500` runs `17 21`), passed event metadata via `env:`, and added `concurrency:` (`group: premarket-scan-sheet`, `cancel-in-progress: false`).
  - Hardened Google Sheets sync (`src/orderflow/storage/sheets.py`, `src/orderflow/cli.py`): switched `upsert_scan_rows` to append-only at the bottom (`select_rows_to_append` + `append_rows(..., table_range="A1")`, zero `ws.clear()` / full-sheet rewrites, deduped by `(trade_date, symbol)`), narrowed `_get_or_create_worksheet` catch to `gspread.WorksheetNotFound`, and skipped Sheets sync when `rows` is empty (prevents holiday runs from touching the sheet).
- **`2026-12-30` — Automated 6pm ET Premarket Scanner (`39b10bd`):**
  - Added `orderflow scan-premarket` (`src/orderflow/data/premarket_scanner.py`, `src/orderflow/cli.py`, `src/orderflow/models.py`).
  - Queries Alpaca historical **SIP** (`feed=sip`, `adjustment=split`) `30m` bars strictly in `[04:00, 09:30) ET` with **no daily-candle prefilter**, catching stocks that hit `>= 20%` above prior regular close even if they dump red before `09:30 ET`.
  - Requires `premarket_volume >= 50,000`, `prev_close > 0`.
  - Float provider order: **`yfinance` -> Massive batch (`GET /stocks/vX/float`, `Authorization: Bearer`) -> SEC EDGAR (`shares_outstanding`)**. Dropped FMP after live testing showed `402` (free-tier gated micro-caps) on `/stable/shares-float` and `403` (deprecated) on `/api/v4/shares_float`.
  - Fallbacks (`massive`, `edgar`) never drop rows `>100M` due to reverse-split lag (e.g. `GMEX` `940.7M` in Massive vs `19k` in `yfinance`; `NWGL` `132.4M` in EDGAR vs `147k` in `yfinance`).
  - Fixed Alpaca 15-minute recent-SIP `403` by capping `fetch_daily_bars` at `(end_date - 1 day) 23:59:59 ET` and both daily/premarket queries at `now_utc - 20m`.
  - Added Google Sheets rolling tab upsert (`src/orderflow/storage/sheets.py`) deduped by `(trade_date, symbol)`, keeping the 9-column schema and encoding float source in `source` (`alpaca_sip+yfinance`, `alpaca_sip+massive`, `alpaca_sip+edgar`, `alpaca_sip+unknown`).
  - Added `.github/workflows/premarket_scan.yml` with dual UTC crons (`0 22 * * 1-5`, `0 23 * * 1-5`) guarded to `TZ=America/New_York` hour `18`, plus manual `workflow_dispatch` backfill inputs and 90-day CSV artifact backups.
  - Fixed `.env` isolation in `tests/test_config_and_manifest.py` using `mock.patch.dict(os.environ, {}, clear=True)`.
  - Synced required Actions repository secrets (`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `MASSIVE_API_KEY`, `GOOGLE_SHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON`).
  - Verified live on GitHub Actions run **`52894036645`** (`success`, `1m22s` total, scan step `34s`, `23/23` resolved via `alpaca_sip+yfinance`, `26` total rows in `premarket_scans` with zero duplicates).
- **`2026-12-17` — TradingView Charts & Pattern Journaling (`813cf0d`):**
  - Switched Databento config to 6 merged lit US equity venues (`ARCX.PILLAR`, `EDGX.PITCH`, `XNAS.ITCH`, `BATS.PITCH`, `MEMX.MEMOIR`, `XNYS.PILLAR`), added `15m` bars.
  - Replaced Plotly with TradingView Lightweight Charts v5 (`app/tv_charts.py`).
  - Upgraded `src/orderflow/states/unsupervised.py` to `StickyGaussianHMM`.
  - Started `docs/patterns.md`.

## Data Inventory Snapshot
- **Databento (`data/manifest.sqlite`):** `$0.4481` / `$50.00` cap (`40` venue-file rows across `10` symbol-days).
  - **5 analyzed symbol-days (6 lit venues + `EQUS.MINI`, `data/processed/*_states.parquet`):** `HUBC` (`2026-12-09`), `MYSZ` (`2026-12-11`), `AUUD`, `NWGL`, `PPCB` (`2026-12-15`).
  - **5 older symbol-days (`EQUS.MINI` only, not analyzed):** `CODX` (`2026-12-09`), `JUNS` (`2026-12-10`), `AIIO` (`2026-12-11`), `GNLN` (`2026-12-14`), `TRUG` (`2026-12-15`).
- **Legacy Screener (`data/processed/candidates.csv`):** `97` candidates (`2026-12-09` to `2026-12-15`).
- **Premarket Scanner (Google Sheet `premarket_scans` + local `data/processed/premarket_scans/`):** `51` total rows (`3` from `2026-12-15` slice + `23` from `2026-12-30` + `25` from `2026-12-31` backfill).

## Test Status
- `.venv/bin/pytest -q`: **29 passed**
- Details & live test logs: `tests/PREMARKET_SCANNER_TEST_LOG.md`

## Known Caveats & Optional Follow-Ups
- **Sub-penny / warrants in premarket scan:** With no price floor and 5-letter symbols kept, entries like `ANGHW` (`$0.0024` warrant) and `HCAI` (`$0.0138`) appear. Filter if desired later.
- **GitHub Actions Node 20 warning:** `actions/checkout@v4`, `setup-python@v5`, `upload-artifact@v4` warn on Node.js 20 deprecation (currently forced onto Node.js 24 cleanly).
- **Security hygiene:** Optional rotation of `MASSIVE_API_KEY` (printed once in an early sandboxed error traceback before switching to `Authorization: Bearer`); optional removal of unused `FMP_API_KEY` from Codespaces secrets.
- **Optional `SEC_USER_AGENT` secret:** Currently defaults to `OrderFlowResearch research@orderflow.local`; set a real contact email in GitHub Actions secrets if EDGAR fallback is heavily used.
- **Float caching:** Consider a `float_cache` sheet tab (7–30 day TTL) if `yfinance` ever rate-limits CI on repeat runners.

## Next Steps (Order Flow Research)
1. Implement detectors & odds evaluation from `docs/patterns.md`:
   - `cvd_pattern` (bullish CVD support divergence)
   - `at_15` (15m OHLC support bounce in skippy tape at `1.25 R/R`)
   - Consolidation breakout + box-top retest with rising CVD (plus failure-case invalidation rules from `AUUD` `10:05–10:45 ET`)
   - `chop_absorption` short-cover hypothesis conditioned on time-of-day and prior drawdown
2. Optionally backfill premarket scan dates via GitHub Actions `workflow_dispatch` or `orderflow scan-premarket --start ... --end ... --write-sheet`.
3. Optionally ingest higher-priority newly scanned runners into Databento (dry-run first!).
