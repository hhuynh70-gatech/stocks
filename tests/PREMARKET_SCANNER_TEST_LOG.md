# Premarket Scanner Local Test Log

- **Date:** `2026-12-30` (ET)
- **Branch:** `feat/premarket-scanner`
- **Dependencies Added Locally:** `gspread==6.2.1`, `google-auth==2.63.7` (matching `pyproject.toml` `[sheets]` extra)
- **Secrets Verified (masked via `orderflow status`):** Alpaca keys, FMP key, `GOOGLE_SERVICE_ACCOUNT_JSON` (`config/googleKey.json`, gitignored), and `GOOGLE_SHEET_ID` all loaded cleanly.

## 1. Automated Unit Tests
- Suite: `tests/test_premarket_scanner.py` + existing repo tests (`tests/test_*.py`)
- Covers:
  - Config defaults (`min_gain_pct: 20.0`, `min_premarket_volume: 50000`, `max_float_shares: 100000000`, `bar_minutes: 30`, `feed: "sip"`, `float_providers: ["fmp", "yfinance"]`)
  - Strict `[04:00, 09:30) ET` premarket bar boundary for both EST and EDT (excludes `09:30+` RTH bars)
  - Spike-then-dump-red detection (`>= 20%` premarket high vs prior regular close captured even if price dumps below prior close before `09:30 ET`)
  - Volume floor (`>= 50,000`), float drop (`> 100M`), unknown float retention (`unknown`)
  - `fetch_daily_bars` end-timestamp cap strictly prior to `end_date` (regression test for Alpaca 15-minute recent-SIP `403` error)
  - Float lookup provider order: FMP `/stable/shares-float` -> FMP `/api/v4/shares_float` -> `yfinance` fallback
  - Empty CSV header emission
  - Google Sheets `merge_sheet_rows` upsert/dedup by `(trade_date, symbol)` and sorting (newest date first, highest gain % first)
  - `.env` isolation test in `tests/test_config_and_manifest.py`

## 2. Live Local Smoke Test (3-Symbol Slice + Dedup Check)
- Command:
  ```bash
  .venv/bin/orderflow scan-premarket --date 2026-12-15 --symbols AUUD NWGL PPCB --write-sheet
  ```
- Result: **PASS** — Alpaca historical SIP returned full premarket `30m` bars, CSV written to `data/processed/premarket_scans/2026-12-15.csv`, Google Sheets upserted cleanly.
  - `AUUD`: `prev_close=1.2700`, `premarket_high=3.6300` (`+185.83%`), `vol=33,813,390`, `float=461,416` (`nano_<1M`)
  - `PPCB`: `prev_close=1.8693`, `premarket_high=3.1600` (`+69.05%`), `vol=17,009,475`, `float=706,403` (`nano_<1M`)
  - `NWGL`: `prev_close=2.1400`, `premarket_high=3.1597` (`+47.65%`), `vol=1,531,834`, `float=147,241` (`nano_<1M`)
- **Deduplication Check (Run #2):** Re-running the identical command kept `premarket_scans` at **`3 total data rows`** (zero duplicates).

## 3. Issues Found & Fixed During Local Testing
1. **`.env` path typo:** `GOOGLE_SERVICE_ACCOUNT_JSON= /config/googleKey.json` had a leading space and leading `/`. Fixed to `GOOGLE_SERVICE_ACCOUNT_JSON=config/googleKey.json`.
2. **Alpaca recent-SIP `403` error:** Initial full-day scan for `2026-12-30` failed with `subscription does not permit querying recent SIP data` because `fetch_daily_bars` requested up to `2026-12-30 23:59 ET` (future / inside the 15-minute SIP embargo).
   - **Fix:** Updated `src/orderflow/data/premarket_scanner.py` so `fetch_daily_bars` ends at `(end_date - 1 day) 23:59:59 ET` and both daily and premarket fetches cap `end` at `now_utc - 20m`. Added regression test `test_fetch_daily_bars_caps_end_before_target_date`.
3. **FMP free-tier endpoint behavior (important note):**
   - `GET /stable/shares-float?symbol=AAPL` -> **`200`** (`floatShares=14,514,267,265`).
   - `GET /stable/shares-float?symbol=AUUD|PPCB|NWGL` -> **`402`** (`Premium Query Parameter` — micro-caps gated on free plan).
   - `GET /api/v4/shares_float` -> **`403`** (`Legacy Endpoint` deprecated for post-Aug 2025 accounts).
   - Automatic **`yfinance` fallback** resolved all micro-cap floats cleanly during local testing. *(Monitor `yfinance` rate limits on GitHub Actions shared IPs during the first remote run.)*

## 4. Live Full-Universe Scan (`2026-12-30`)
- Command:
  ```bash
  .venv/bin/orderflow scan-premarket --date 2026-12-30 --write-sheet
  ```
- Duration: **`35s`** (entire active tradable US equity universe, zero daily-candle prefilter)
- Result: **PASS** — **`23` qualifying rows** written to `data/processed/premarket_scans/2026-12-30.csv` and upserted into Google Sheet tab `premarket_scans` (**`26 total data rows`**: 3 from `2026-12-15` + 23 from `2026-12-30`).
- Top movers captured: `CDT` (`+121.16%`, `22.5k` float), `ANGHW` (`+108.33%`, warrant at `$0.0024`), `SNSC` (`+81.84%`, `9.2M` float), `GMEX` (`+68.53%`, `19k` float), `SGLY` (`+56.52%`, `560k` float), `JLHL` (`+55.09%`, `3.9M` float), `XHG` (`+54.23%`, `41.9M` float), `OBAI` (`+48.25%`, `232k` float), `WXM` (`+47.89%`, `955k` float), `OLOX` (`+45.25%`, `7.5M` float).
- All 23 rows resolved float shares (`0` unknown).

## 5. Observed Optional Follow-Ups (Not Blocking)
- `ANGHW` (`$0.0024`, warrant) and `HCAI` (`$0.0138`) appeared because there is no minimum price floor and 5-letter warrant symbols (`*W`) aren't excluded.
- Remove the deprecated `/api/v4/shares_float` call in `lookup_float_shares` to save one extra `403` HTTP round-trip per micro-cap.

## 6. Follow-Up Update: Dropped FMP, Added SEC EDGAR Fallback (`yfinance` -> `edgar`)
- **Changes:**
  - Dropped FMP from `premarket_scanner` (`float_providers: ["yfinance", "edgar"]` in `config/settings.yaml`, removed `FMP_API_KEY` from `.github/workflows/premarket_scan.yml`, explicitly installed `curl_cffi` in CI).
  - Added lazy-loaded SEC EDGAR ticker->CIK lookup (`company_tickers.json`) and `companyfacts` `EntityCommonStockSharesOutstanding` / `CommonStockSharesOutstanding` extractor in `src/orderflow/data/premarket_scanner.py`.
  - Encoded float provider directly in the existing `source` column (`alpaca_sip+yfinance`, `alpaca_sip+edgar`, `alpaca_sip+unknown`) without changing the 9-column Google Sheet schema.
  - Added `yfinance` jitter pacing (`0.5x–1.0x` of `yfinance_delay_sec`).
- **Automated Tests:** `.venv/bin/pytest -q` -> **`25 passed in 0.45s`**, `ruff check` -> **All checks passed**, workflow YAML -> **OK**.
- **Live SEC EDGAR Verification (`providers=("edgar",)`):**
  - `company_tickers.json`: **`10,315` tickers loaded** (free, no API key required).
  - `AUUD` (`CIK 0001554818`): **`6,913,620`** (`edgar`) vs `461,416` (`yfinance`)
  - `PPCB` (`CIK 0001517681`): **`1,048,247`** (`edgar`) vs `706,403` (`yfinance`)
  - `NWGL` (`CIK 0001948294`): **`132,425,321`** (`edgar`) vs `147,241` (`yfinance`)
- **Caveat discovered:** EDGAR `companyfacts` reports **unadjusted filing `shares_outstanding`**, which can differ dramatically from post-reverse-split or true free float (e.g., `NWGL` is `132M` in EDGAR vs `147k` float in `yfinance`, meaning a strict `>100M` drop applied to EDGAR would have dropped `NWGL` if `yfinance` failed). Keep `source` tagged (`+edgar`) so EDGAR values are clearly distinguishable.

## 7. Follow-Up Update: Added Massive Batch Fallback (`yfinance` -> `massive` -> `edgar`)
- **Live Massive Test (`GET /stocks/vX/float?ticker.any_of=...`, `Authorization: Bearer` header):**
  - Single batch call returned **`23 / 26`** tickers (`status: 200`, `next_url=False`).
  - Clean stocks matched `yfinance` ~1.00x (`PPCB`, `SNSC`, `QTEX`, `BTCS`, `FLL`, `OXBR`).
  - Stale reverse-split lag confirmed on micro-caps (`GMEX`: `940.7M` vs `19k`; `CDT`: `6.8M` vs `22.5k`; `AUUD`: `6.9M` vs `461k`; `IMCC`: `1.2M` vs `9.4k`; `HCAI`: `5.7M` vs `51.8k`; `TRNR`: `1.6M` vs `52k`).
  - Missing in Massive: `NWGL`, `ANGHW`, `XHG`.
- **Policy:** `float_providers: ["yfinance", "massive", "edgar"]`. Neither `massive` nor `edgar` drops rows `> 100M` (kept with `float_tier = unknown` and tagged `alpaca_sip+massive` / `alpaca_sip+edgar`). Massive uses `Authorization: Bearer` header so keys never appear in URLs or tracebacks.
