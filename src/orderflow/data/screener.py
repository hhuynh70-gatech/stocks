"""Hybrid low-float daily gapper screener & priority ranker.

Uses free historical daily bars (Alpaca Trading + Market Data free tier) and
free float lookups (yfinance / FMP free tier) + optional manual CSV watchlists
so zero Databento credits are spent discovering tickers.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd
import requests

from orderflow.config import AppConfig, ScreenerConfig
from orderflow.models import FloatTier, GainTier, GapperCandidate


def classify_gain_tier(gain_pct: float, cfg: ScreenerConfig) -> GainTier | None:
    if gain_pct >= cfg.gain_tiers_pct.tier_1:
        return GainTier.TIER_70_PLUS
    if gain_pct >= cfg.gain_tiers_pct.tier_2:
        return GainTier.TIER_50_PLUS
    if gain_pct >= cfg.gain_tiers_pct.tier_3:
        return GainTier.TIER_20_PLUS
    return None


def classify_float_tier(
    float_shares: float | None,
    volume: int,
    cfg: ScreenerConfig,
    allow_unknown: bool = False,
) -> FloatTier | None:
    """Classify float tier using user's priority & high-volume medium-float rules."""
    fl = cfg.float_limits
    if float_shares is None or float_shares <= 0:
        return FloatTier.UNKNOWN if allow_unknown else None
    if float_shares <= fl.nano_max_shares:
        return FloatTier.NANO
    if float_shares <= fl.low_max_shares:
        return FloatTier.LOW
    if float_shares <= fl.medium_max_shares and volume >= fl.medium_float_min_volume:
        return FloatTier.MEDIUM_HIGH_VOL
    return None


def rank_candidates(candidates: list[GapperCandidate]) -> list[GapperCandidate]:
    """Sort candidates: >70% before >50% before >20%, then nano (<1M) -> low (<20M) -> med high-vol."""
    gain_order = {
        GainTier.TIER_70_PLUS: 0,
        GainTier.TIER_50_PLUS: 1,
        GainTier.TIER_20_PLUS: 2,
        GainTier.MANUAL: 3,
    }
    float_order = {
        FloatTier.NANO: 0,
        FloatTier.LOW: 1,
        FloatTier.MEDIUM_HIGH_VOL: 2,
        FloatTier.UNKNOWN: 3,
    }

    sorted_cands = sorted(
        candidates,
        key=lambda c: (
            gain_order.get(c.gain_tier, 99),
            float_order.get(c.float_tier, 99),
            -c.gain_pct,
            -c.volume,
        ),
    )
    ranked: list[GapperCandidate] = []
    for idx, cand in enumerate(sorted_cands, start=1):
        ranked.append(cand.model_copy(update={"priority_rank": idx}))
    return ranked


def screen_from_daily_bars(
    bars_df: pd.DataFrame,
    float_lookup: Callable[[str], float | None],
    cfg: ScreenerConfig,
    target_dates: Iterable[str] | None = None,
    allow_unknown_float: bool = False,
    source: str = "alpaca",
) -> list[GapperCandidate]:
    """Screen a multi-symbol daily OHLCV DataFrame for low-float >20%/50%/70% gainers.

    Expected columns: `symbol`, `trade_date` (YYYY-MM-DD), `open`, `high`, `low`, `close`, `volume`.
    """
    if bars_df.empty:
        return []

    df = bars_df.copy()
    df["symbol"] = df["symbol"].astype(str).str.upper()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values(["symbol", "trade_date"]).reset_index(drop=True)
    df["prev_close"] = df.groupby("symbol")["close"].shift(1)
    df = df.dropna(subset=["prev_close"])
    df = df[df["prev_close"] > 0]

    df["gain_pct"] = ((df["high"] - df["prev_close"]) / df["prev_close"]) * 100.0
    df["dollar_volume"] = df["close"] * df["volume"]

    if target_dates is not None:
        target_set = set(target_dates)
        df = df[df["trade_date"].isin(target_set)]

    # Pre-filter by price, volume, dollar volume (> $1M default), and minimum gain tier
    df = df[
        (df["prev_close"] >= cfg.min_price_usd)
        & (df["prev_close"] <= cfg.max_price_usd)
        & (df["volume"] >= cfg.min_daily_volume)
        & (df["dollar_volume"] > cfg.min_dollar_volume)
        & (df["gain_pct"] >= cfg.gain_tiers_pct.tier_3)
    ]

    float_cache: dict[str, float | None] = {}
    candidates_by_date: dict[str, list[GapperCandidate]] = {}

    for row in df.itertuples(index=False):
        sym = row.symbol
        gain_tier = classify_gain_tier(float(row.gain_pct), cfg)
        if gain_tier is None:
            continue

        if sym not in float_cache:
            float_cache[sym] = float_lookup(sym)
        fl_shares = float_cache[sym]

        float_tier = classify_float_tier(
            fl_shares,
            int(row.volume),
            cfg,
            allow_unknown=allow_unknown_float,
        )
        if float_tier is None:
            continue

        cand = GapperCandidate(
            trade_date=row.trade_date,
            symbol=sym,
            prev_close=float(row.prev_close),
            open_price=float(row.open),
            high_price=float(row.high),
            close_price=float(row.close),
            volume=int(row.volume),
            dollar_volume=round(float(row.dollar_volume), 2),
            gain_pct=round(float(row.gain_pct), 2),
            gain_tier=gain_tier,
            float_shares=fl_shares,
            float_tier=float_tier,
            source=source,
        )
        candidates_by_date.setdefault(row.trade_date, []).append(cand)

    final: list[GapperCandidate] = []
    for dt in sorted(candidates_by_date.keys()):
        day_ranked = rank_candidates(candidates_by_date[dt])[: cfg.max_candidates_per_day]
        final.extend(day_ranked)

    return rank_candidates(final)


def load_csv_watchlist(csv_path: Path, cfg: ScreenerConfig) -> list[GapperCandidate]:
    """Load a manual CSV watchlist (`date,symbol[,float_shares,gain_pct,volume,notes]`)."""
    candidates: list[GapperCandidate] = []
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            sym = (row.get("symbol") or "").strip().upper()
            dt = (row.get("date") or row.get("trade_date") or "").strip()
            if not sym or not dt:
                continue

            fl_raw = (row.get("float_shares") or "").strip()
            fl_shares = float(fl_raw) if fl_raw else None
            vol_raw = (row.get("volume") or "").strip()
            volume = int(float(vol_raw)) if vol_raw else 0
            gain_raw = (row.get("gain_pct") or "").strip()
            gain_pct = float(gain_raw) if gain_raw else 0.0

            gain_tier = classify_gain_tier(gain_pct, cfg) or GainTier.MANUAL
            float_tier = (
                classify_float_tier(fl_shares, max(volume, cfg.float_limits.medium_float_min_volume), cfg, allow_unknown=True)
                or FloatTier.UNKNOWN
            )
            candidates.append(
                GapperCandidate(
                    trade_date=dt,
                    symbol=sym,
                    prev_close=float(row.get("prev_close") or 0.0),
                    open_price=float(row.get("open_price") or 0.0),
                    high_price=float(row.get("high_price") or 0.0),
                    close_price=float(row.get("close_price") or 0.0),
                    volume=volume,
                    gain_pct=gain_pct,
                    gain_tier=gain_tier,
                    float_shares=fl_shares,
                    float_tier=float_tier,
                    source="csv_watchlist",
                    notes=(row.get("notes") or "").strip(),
                )
            )
    return rank_candidates(candidates)


def save_candidates_csv(candidates: list[GapperCandidate], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [c.model_dump(mode="json") for c in candidates]
    pd.DataFrame(rows).to_csv(out_path, index=False)
    return out_path


class HybridGapperScreener:
    """Fetches US active equities daily bars from Alpaca free tier + float via yfinance/FMP."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def fetch_float_shares(self, symbol: str) -> float | None:
        """Try yfinance first (free, no key), then FMP free tier if configured."""
        try:
            import yfinance as yf

            info = yf.Ticker(symbol).info or {}
            fl = info.get("floatShares") or info.get("sharesOutstanding")
            if fl and float(fl) > 0:
                return float(fl)
        except Exception:
            pass

        fmp_key = self.config.secrets.fmp_api_key
        if fmp_key:
            try:
                resp = requests.get(
                    "https://financialmodelingprep.com/api/v4/shares_float",
                    params={"symbol": symbol, "apikey": fmp_key.get_secret_value()},
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list) and data:
                        fl = data[0].get("floatShares") or data[0].get("outstandingShares")
                        if fl and float(fl) > 0:
                            return float(fl)
            except Exception:
                pass
        return None

    def fetch_alpaca_universe_bars(
        self,
        start_date: str,
        end_date: str,
        symbols: list[str] | None = None,
        batch_size: int = 200,
    ) -> pd.DataFrame:
        """Pull daily bars from Alpaca free historical market data across active US equities."""
        api_key = self.config.secrets.alpaca_api_key
        secret_key = self.config.secrets.alpaca_secret_key
        if not api_key or not secret_key:
            raise RuntimeError(
                "ALPACA_API_KEY and ALPACA_SECRET_KEY are required for Alpaca historical screening. "
                "Add them to `.env` or use `--watchlist` with a CSV file."
            )

        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        from alpaca.trading.client import TradingClient
        from alpaca.trading.enums import AssetClass, AssetStatus
        from alpaca.trading.requests import GetAssetsRequest

        if symbols is None:
            trading = TradingClient(
                api_key.get_secret_value(),
                secret_key.get_secret_value(),
                paper=self.config.secrets.alpaca_paper,
            )
            assets = trading.get_all_assets(
                GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY)
            )
            symbols = [
                a.symbol
                for a in assets
                if a.tradable and a.symbol.isalpha() and len(a.symbol) <= 5
            ]

        data_client = StockHistoricalDataClient(
            api_key.get_secret_value(),
            secret_key.get_secret_value(),
        )
        # Pad start by 5 calendar days so `prev_close` is available for `start_date`
        padded_start = (datetime.strptime(start_date, "%Y-%m-%d") - timedelta(days=5)).strftime("%Y-%m-%d")

        frames: list[pd.DataFrame] = []
        for idx in range(0, len(symbols), batch_size):
            batch = symbols[idx : idx + batch_size]
            req = StockBarsRequest(
                symbol_or_symbols=batch,
                timeframe=TimeFrame.Day,
                start=datetime.strptime(padded_start, "%Y-%m-%d"),
                end=datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1),
            )
            bars = data_client.get_stock_bars(req).df
            if bars is None or bars.empty:
                continue
            bars = bars.reset_index()
            bars["trade_date"] = pd.to_datetime(bars["timestamp"]).dt.tz_convert(self.config.timezone).dt.strftime("%Y-%m-%d")
            frames.append(bars[["symbol", "trade_date", "open", "high", "low", "close", "volume"]])

        if not frames:
            return pd.DataFrame(columns=["symbol", "trade_date", "open", "high", "low", "close", "volume"])
        return pd.concat(frames, ignore_index=True)

    def screen(
        self,
        start_date: str,
        end_date: str,
        symbols: list[str] | None = None,
        allow_unknown_float: bool = False,
    ) -> list[GapperCandidate]:
        bars_df = self.fetch_alpaca_universe_bars(start_date, end_date, symbols=symbols)
        if bars_df.empty:
            return []
        target_dates = sorted(
            d for d in bars_df["trade_date"].unique() if start_date <= d <= end_date
        )
        return screen_from_daily_bars(
            bars_df=bars_df,
            float_lookup=self.fetch_float_shares,
            cfg=self.config.screener,
            target_dates=target_dates,
            allow_unknown_float=allow_unknown_float,
            source="alpaca",
        )
