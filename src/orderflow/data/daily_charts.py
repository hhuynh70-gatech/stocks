"""Multi-day daily chart fetcher & context indicator calculator (zero Databento credits)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from orderflow.config import AppConfig


def enrich_daily_chart(df: pd.DataFrame) -> pd.DataFrame:
    """Add daily context indicators (SMA20, SMA50, Gap %, Range %, Dollar Volume)."""
    if df.empty:
        return df
    out = df.sort_values("trade_date").reset_index(drop=True).copy()
    out["prev_close"] = out["close"].shift(1)
    out["gap_pct"] = np.where(
        out["prev_close"] > 0,
        ((out["open"] - out["prev_close"]) / out["prev_close"]) * 100.0,
        0.0,
    )
    out["day_return_pct"] = np.where(
        out["prev_close"] > 0,
        ((out["close"] - out["prev_close"]) / out["prev_close"]) * 100.0,
        0.0,
    )
    out["high_from_prev_close_pct"] = np.where(
        out["prev_close"] > 0,
        ((out["high"] - out["prev_close"]) / out["prev_close"]) * 100.0,
        0.0,
    )
    out["sma_20"] = out["close"].rolling(20, min_periods=1).mean()
    out["sma_50"] = out["close"].rolling(50, min_periods=1).mean()
    out["dollar_volume"] = out["close"] * out["volume"]
    out["is_green_day"] = out["close"] >= out["open"]
    return out


class DailyChartRepository:
    """Caches daily OHLCV context locally via Alpaca (with yfinance fallback)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.config.storage.ensure_dirs()

    def _cache_paths(self, symbol: str) -> tuple[Path, Path]:
        sym = symbol.upper()
        base = self.config.storage.parquet_daily_dir
        return base / f"{sym}.parquet", base / f"{sym}.csv"

    def load_cached(self, symbol: str) -> pd.DataFrame | None:
        pq, csv_path = self._cache_paths(symbol)
        if pq.exists():
            try:
                return pd.read_parquet(pq)
            except Exception:
                pass
        if csv_path.exists():
            return pd.read_csv(csv_path)
        return None

    def save_cached(self, symbol: str, df: pd.DataFrame) -> Path:
        pq, csv_path = self._cache_paths(symbol)
        pq.parent.mkdir(parents=True, exist_ok=True)
        try:
            df.to_parquet(pq, index=False)
            return pq
        except Exception:
            df.to_csv(csv_path, index=False)
            return csv_path

    def fetch_daily_chart(
        self,
        symbol: str,
        end_date: str,
        lookback_days: int | None = None,
        force_refresh: bool = False,
    ) -> pd.DataFrame:
        sym = symbol.upper()
        if not force_refresh:
            cached = self.load_cached(sym)
            if cached is not None and not cached.empty and end_date in set(cached["trade_date"].astype(str)):
                return cached[cached["trade_date"].astype(str) <= end_date].reset_index(drop=True)

        days = lookback_days or self.config.screener.daily_lookback_days
        start_dt = (datetime.strptime(end_date, "%Y-%m-%d") - timedelta(days=int(days * 1.6))).strftime("%Y-%m-%d")

        raw = self._fetch_from_alpaca(sym, start_dt, end_date)
        if raw is None or raw.empty:
            raw = self._fetch_from_yfinance(sym, start_dt, end_date)

        if raw is None or raw.empty:
            return pd.DataFrame(
                columns=["symbol", "trade_date", "open", "high", "low", "close", "volume"]
            )

        enriched = enrich_daily_chart(raw)
        self.save_cached(sym, enriched)
        return enriched

    def _fetch_from_alpaca(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame | None:
        api_key = self.config.secrets.alpaca_api_key
        secret_key = self.config.secrets.alpaca_secret_key
        if not api_key or not secret_key:
            return None
        try:
            from alpaca.data.historical import StockHistoricalDataClient
            from alpaca.data.requests import StockBarsRequest
            from alpaca.data.timeframe import TimeFrame

            client = StockHistoricalDataClient(api_key.get_secret_value(), secret_key.get_secret_value())
            req = StockBarsRequest(
                symbol_or_symbols=[symbol],
                timeframe=TimeFrame.Day,
                start=datetime.strptime(start_date, "%Y-%m-%d"),
                end=datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1),
            )
            df = client.get_stock_bars(req).df
            if df is None or df.empty:
                return None
            df = df.reset_index()
            df["trade_date"] = pd.to_datetime(df["timestamp"]).dt.tz_convert(self.config.timezone).dt.strftime("%Y-%m-%d")
            return df[["symbol", "trade_date", "open", "high", "low", "close", "volume"]]
        except Exception:
            return None

    def _fetch_from_yfinance(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame | None:
        try:
            import yfinance as yf

            end_plus = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
            hist = yf.download(symbol, start=start_date, end=end_plus, progress=False, auto_adjust=False)
            if hist is None or hist.empty:
                return None
            hist = hist.reset_index()
            # Handle multi-index columns if present
            if isinstance(hist.columns, pd.MultiIndex):
                hist.columns = [c[0] for c in hist.columns]
            out = pd.DataFrame(
                {
                    "symbol": symbol,
                    "trade_date": pd.to_datetime(hist["Date"]).dt.strftime("%Y-%m-%d"),
                    "open": hist["Open"].astype(float),
                    "high": hist["High"].astype(float),
                    "low": hist["Low"].astype(float),
                    "close": hist["Close"].astype(float),
                    "volume": hist["Volume"].astype(int),
                }
            )
            return out
        except Exception:
            return None
