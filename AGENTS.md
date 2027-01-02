# Order Flow & Market State Research Platform — Agent Guide

## Purpose
Stage 1 research platform for low-float US equity runners (`tbbo` order flow analysis, market state detection, forward MFE/MAE odds, and automated 6pm ET premarket scanning).

## Architecture Map
- `src/orderflow/cli.py` — CLI entry point (`orderflow status | screen | scan-premarket | ingest | daily | analyze | load-questdb`)
- `src/orderflow/config.py` + `config/settings.yaml` + `config/states.yaml` — Pydantic config & YAML parameters
- `src/orderflow/models.py` — Shared data models (`GapperCandidate`, `PremarketScanRow`, `FloatTier`, `CostEstimate`, `StateSegment`)
- `src/orderflow/data/` — Alpaca screener (`screener.py`), premarket scanner (`premarket_scanner.py`), Databento 6-venue `tbbo` client, SQLite manifest dedup, daily charts
- `src/orderflow/features/` — `10s`/`1m`/`5m`/`15m`, volume, and tick bars + order flow score / CVD / tape speed features
- `src/orderflow/states/` — `RuleStateDetector` & `StickyGaussianHMM` (`StateDetectorRegistry`)
- `src/orderflow/research/` — Pipeline & forward Long/Short MFE/MAE odds engine
- `src/orderflow/storage/` — QuestDB ILP loader (`questdb_loader.py`) & Google Sheets upsert sync (`sheets.py`)
- `app/dashboard.py` + `app/tv_charts.py` — Streamlit dashboard with TradingView Lightweight Charts v5
- `.github/workflows/premarket_scan.yml` — Automated 6pm ET weekday premarket scanner
- `tests/` — `unittest` suite + `tests/PREMARKET_SCANNER_TEST_LOG.md`

## Key Commands
- `.venv/bin/pytest -q` — Run unit tests (27 tests)
- `.venv/bin/ruff check src app tests` — Lint check (`target-version = "py39"`)
- `.venv/bin/orderflow status` — Masked secret check, Databento spend, QuestDB health
- `.venv/bin/orderflow scan-premarket --date YYYY-MM-DD [--write-sheet]` — Run premarket scanner
- `.venv/bin/orderflow ingest --watchlist <csv>` — Dry-run Databento cost check (add `--execute` only after approval)
- `.venv/bin/streamlit run app/dashboard.py` — Launch visual research dashboard

## Hard Guardrails
- **Never read, print, or commit secrets:** `.env`, `config/googleKey.json`. Use `orderflow status` for masked verification, pass keys via stdin (`gh secret set`) or `Authorization: Bearer` headers (never put API keys in URL query strings).
- **Never commit generated market data/CSVs:** `data/raw/`, `data/parquet/`, `data/processed/`, `data/manifest.sqlite`.
- **Databento budget:** Always dry-run `orderflow ingest` before `--execute`; respect `data/manifest.sqlite` dedup and spend caps in `config/settings.yaml`.
- **Premarket scanner float policy:** Provider order is `yfinance` -> Massive batch (`/stocks/vX/float`) -> SEC EDGAR (`shares_outstanding`). **Never drop** rows `>100M` on `massive` or `edgar` fallbacks (both lag reverse splits); keep them tagged `float_tier=unknown` and record the provider in `source` (`alpaca_sip+yfinance`, `alpaca_sip+massive`, `alpaca_sip+edgar`).
- **Alpaca SIP 15m embargo:** Free historical SIP rejects queries within the last 15 minutes (`403`). Keep query end timestamps strictly before `now - 20m` (and daily `prev_close` fetches strictly prior to `end_date`).
- **GitHub Actions secrets:** Scheduled workflows only read **Actions -> Repository secrets** (not Codespaces secrets), and `schedule` crons only run from `main`.
- **Avoid look-ahead bias (hard research guardrail):** Never compute scalers (`mean`/`std`), fit models/clusters (e.g. HMM), or assign semantic cluster labels on the same day or full sequence being evaluated, and never use backward passes/Viterbi backtracking for causal, replay, or live signals — train strictly on prior days and use forward-only filtering (`alpha[t]`). Keep `attach_forward_outcomes()` strictly for outcome measurement, never as a feature. Note: `src/orderflow/states/unsupervised.py` currently fits/scales/Viterbi-decodes on the same full day (exploratory only); `features/orderflow.py` and `states/rules.py` are causal.
- **Keep `.github/modernize/` untracked/excluded** when staging files.

## Context & Handoff Docs
- `docs/FEATURES.md` — Completed vs. incomplete feature tracker (update when shipping or scoping features).
- `docs/STATUS.md` — Current progress, cached data inventory, known issues, and next steps (update at the end of each working session).
- `docs/patterns.md` — Domain research notes, chart examples, and pattern hypotheses.
- `tests/PREMARKET_SCANNER_TEST_LOG.md` — Local + cloud verification history for the premarket scanner.
