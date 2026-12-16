# Order Flow & Market State Research Platform (Stage 1)

Stage 1 research platform for analyzing nanosecond `tbbo` order flow across low-float daily gainers (`>70%`, `>50%`, `>20%`), comparing intraday market states (`10s`, `1m`, `5m`, volume/tick bars, and unsupervised ML regimes) alongside multi-day daily charts.

## Quick Start

1. **Install `uv` (recommended) and sync dependencies (Python 3.11+ via `uv`):**
   ```bash
   brew install uv
   uv python install 3.12
   uv sync --extra dev
   ```
2. **Configure API keys safely:**
   ```bash
   cp .env.example .env
   # Edit .env with your Databento & Alpaca keys (.env is gitignored)
   ```
3. **Start local QuestDB (optional, for time-series SQL & `ASOF JOIN` learning):**
   ```bash
   docker compose up -d
   # Web SQL Console: http://127.0.0.1:9000
   ```
4. **Run Stage 1 workflow:**
   ```bash
   # Screen historical low-float gainers (zero Databento credits used)
   uv run orderflow screen --start 2025-12-01 --end 2025-12-05

   # Dry-run Databento cost check before downloading
   uv run orderflow ingest --watchlist data/processed/candidates.csv --dry-run

   # Download prioritized >70% -> >50% -> >20% tbbo ticks up to credit cap
   uv run orderflow ingest --watchlist data/processed/candidates.csv --execute

   # Compute bars, market states, order flow scores & Long/Short odds
   uv run orderflow analyze --symbol ABCD --date 2025-12-10

   # Load cached ticks & states into QuestDB
   uv run orderflow load-questdb --symbol ABCD --date 2025-12-10

   # Launch visual comparison dashboard
   uv run streamlit run app/dashboard.py
   ```

## Run Tests
```bash
uv run pytest
# or with system python3 for core unit tests:
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
```
