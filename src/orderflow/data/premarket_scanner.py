"""Premarket spiker scanner (04:00-09:30 ET) using Alpaca historical SIP + yfinance/Massive/SEC EDGAR."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from orderflow.config import AppConfig, PremarketScannerConfig
from orderflow.models import FloatTier, PremarketScanRow

PREMARKET_SCAN_COLUMNS = [
    "trade_date",
    "symbol",
    "prev_close",
    "premarket_high",
    "premarket_gain_pct",
    "premarket_volume",
    "float_shares",
    "float_tier",
    "source",
]


def _parse_hhmm(hhmm: str) -> tuple[int, int]:
    hour_str, minute_str = hhmm.strip().split(":", 1)
    return int(hour_str), int(minute_str)


def classify_premarket_float_tier(
    float_shares: float | None,
    max_float_shares: float = 100_000_000.0,
) -> FloatTier | None:
    """Classify float for premarket scan: drop confirmed > max_float_shares, keep unknown tagged."""
    if float_shares is None or float_shares <= 0:
        return FloatTier.UNKNOWN
    if float_shares > max_float_shares:
        return None
    if float_shares <= 1_000_000:
        return FloatTier.NANO
    if float_shares <= 20_000_000:
        return FloatTier.LOW
    return FloatTier.MEDIUM


def fetch_massive_free_float_map(
    symbols: Iterable[str],
    api_key: str,
    timeout_sec: float = 15.0,
    batch_size: int = 100,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, float]:
    """Batch-fetch latest free float shares from Massive (/stocks/vX/float) via Bearer auth."""
    clean_syms = sorted({s.upper().strip() for s in symbols if s and s.strip()})
    if not clean_syms or not api_key:
        return {}

    getter = http_get or requests.get
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    out: dict[str, float] = {}

    for idx in range(0, len(clean_syms), batch_size):
        chunk = clean_syms[idx : idx + batch_size]
        try:
            resp = getter(
                "https://api.massive.com/stocks/vX/float",
                params={"ticker.any_of": ",".join(chunk), "limit": min(max(len(chunk), 100), 5000)},
                headers=headers,
                timeout=timeout_sec,
            )
            if getattr(resp, "status_code", 0) != 200:
                continue
            payload = resp.json()
            if not isinstance(payload, dict):
                continue
            for item in payload.get("results") or []:
                if not isinstance(item, dict):
                    continue
                ticker = str(item.get("ticker") or "").upper().strip()
                raw_val = item.get("free_float")
                if not ticker or raw_val is None:
                    continue
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    continue
                if val > 0:
                    out[ticker] = val
        except Exception:
            continue
    return out


def fetch_sec_ticker_cik_map(
    user_agent: str,
    timeout_sec: float = 10.0,
    http_get: Callable[..., Any] | None = None,
) -> dict[str, str]:
    """Fetch SEC EDGAR ticker -> 10-digit zero-padded CIK mapping."""
    getter = http_get or requests.get
    try:
        resp = getter(
            "https://www.sec.gov/files/company_tickers.json",
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout_sec,
        )
        if getattr(resp, "status_code", 0) != 200:
            return {}
        payload = resp.json()
        if not isinstance(payload, dict):
            return {}
        cik_map: dict[str, str] = {}
        for item in payload.values():
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or "").upper().strip()
            cik_raw = item.get("cik_str")
            if ticker and cik_raw is not None:
                cik_map[ticker] = str(cik_raw).zfill(10)
        return cik_map
    except Exception:
        return {}


def extract_edgar_shares_outstanding(companyfacts_payload: Any) -> float | None:
    """Extract the most recent shares outstanding from SEC EDGAR companyfacts JSON.

    Prefers `dei.EntityCommonStockSharesOutstanding` (cover page) over
    `us-gaap.CommonStockSharesOutstanding`, picking the latest `(end, filed)` entry.
    Note: this is shares outstanding (upper bound for float_shares), not free float.
    """
    if not isinstance(companyfacts_payload, dict):
        return None
    facts = companyfacts_payload.get("facts")
    if not isinstance(facts, dict):
        return None

    candidate_paths = (
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "CommonStockSharesOutstanding"),
    )
    for namespace, concept in candidate_paths:
        ns_obj = facts.get(namespace)
        if not isinstance(ns_obj, dict):
            continue
        concept_obj = ns_obj.get(concept)
        if not isinstance(concept_obj, dict):
            continue
        units = concept_obj.get("units")
        if not isinstance(units, dict):
            continue
        entries = units.get("shares")
        if not isinstance(entries, list) or not entries:
            continue

        valid: list[tuple[str, str, float]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_val = entry.get("val")
            if raw_val is None:
                continue
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if val <= 0:
                continue
            end_dt = str(entry.get("end") or "")
            filed_dt = str(entry.get("filed") or "")
            valid.append((end_dt, filed_dt, val))

        if valid:
            valid.sort(key=lambda item: (item[0], item[1]))
            return valid[-1][2]
    return None


def _lookup_shares_edgar(
    symbol: str,
    cik_map: dict[str, str],
    user_agent: str,
    timeout_sec: float = 10.0,
    http_get: Callable[..., Any] | None = None,
) -> float | None:
    cik = cik_map.get(symbol.upper().strip())
    if not cik:
        return None
    getter = http_get or requests.get
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    try:
        resp = getter(
            url,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout_sec,
        )
        if getattr(resp, "status_code", 0) != 200:
            return None
        return extract_edgar_shares_outstanding(resp.json())
    except Exception:
        return None


def _lookup_float_yfinance(
    symbol: str,
    delay_sec: float = 1.0,
    max_retries: int = 2,
    yf_ticker_factory: Callable[[str], Any] | None = None,
) -> float | None:
    if yf_ticker_factory is None:
        import yfinance as yf

        yf_ticker_factory = yf.Ticker

    for attempt in range(max_retries + 1):
        try:
            info = yf_ticker_factory(symbol).info or {}
            raw = info.get("floatShares") or info.get("sharesOutstanding")
            if raw is not None and float(raw) > 0:
                return float(raw)
            return None
        except Exception:
            if attempt < max_retries and delay_sec > 0:
                time.sleep(delay_sec * (attempt + 1))
    return None


def lookup_float_with_source(
    symbol: str,
    providers: Iterable[str] = ("yfinance", "massive", "edgar"),
    massive_api_key: str | None = None,
    massive_float_map: dict[str, float] | None = None,
    sec_user_agent: str = "OrderFlowResearch research@orderflow.local",
    edgar_cik_map: dict[str, str] | None = None,
    edgar_timeout_sec: float = 10.0,
    yfinance_delay_sec: float = 1.0,
    max_yfinance_retries: int = 2,
    http_get: Callable[..., Any] | None = None,
    yf_ticker_factory: Callable[[str], Any] | None = None,
) -> tuple[float | None, str]:
    """Lookup float shares using configured order (default: yfinance -> Massive -> SEC EDGAR)."""
    sym = symbol.upper().strip()
    for provider in providers:
        name = provider.lower().strip()
        if name == "yfinance":
            if yfinance_delay_sec > 0:
                time.sleep(random.uniform(yfinance_delay_sec * 0.5, yfinance_delay_sec))
            val = _lookup_float_yfinance(
                sym,
                delay_sec=yfinance_delay_sec,
                max_retries=max_yfinance_retries,
                yf_ticker_factory=yf_ticker_factory,
            )
            if val is not None:
                return val, "yfinance"
        elif name == "massive":
            if massive_float_map is not None:
                val = massive_float_map.get(sym)
            elif massive_api_key:
                val = fetch_massive_free_float_map(
                    [sym], api_key=massive_api_key, http_get=http_get
                ).get(sym)
            else:
                val = None
            if val is not None and val > 0:
                return float(val), "massive"
        elif name == "edgar":
            cik_map = edgar_cik_map if edgar_cik_map is not None else fetch_sec_ticker_cik_map(
                user_agent=sec_user_agent,
                timeout_sec=edgar_timeout_sec,
                http_get=http_get,
            )
            val = _lookup_shares_edgar(
                sym,
                cik_map=cik_map,
                user_agent=sec_user_agent,
                timeout_sec=edgar_timeout_sec,
                http_get=http_get,
            )
            if val is not None:
                return val, "edgar"
    return None, "unknown"


def lookup_float_shares(
    symbol: str,
    providers: Iterable[str] = ("yfinance", "massive", "edgar"),
    massive_api_key: str | None = None,
    massive_float_map: dict[str, float] | None = None,
    sec_user_agent: str = "OrderFlowResearch research@orderflow.local",
    edgar_cik_map: dict[str, str] | None = None,
    edgar_timeout_sec: float = 10.0,
    yfinance_delay_sec: float = 1.0,
    max_yfinance_retries: int = 2,
    http_get: Callable[..., Any] | None = None,
    yf_ticker_factory: Callable[[str], Any] | None = None,
) -> float | None:
    """Convenience wrapper returning just the float/shares value."""
    val, _ = lookup_float_with_source(
        symbol,
        providers=providers,
        massive_api_key=massive_api_key,
        massive_float_map=massive_float_map,
        sec_user_agent=sec_user_agent,
        edgar_cik_map=edgar_cik_map,
        edgar_timeout_sec=edgar_timeout_sec,
        yfinance_delay_sec=yfinance_delay_sec,
        max_yfinance_retries=max_yfinance_retries,
        http_get=http_get,
        yf_ticker_factory=yf_ticker_factory,
    )
    return val


def filter_premarket_bars(
    bars_df: pd.DataFrame,
    tz_name: str = "America/New_York",
    start_hm: str = "04:00",
    end_hm: str = "09:30",
) -> pd.DataFrame:
    """Keep only bars strictly inside [start_hm, end_hm) in ET so 09:30+ RTH bars never leak in."""
    if bars_df.empty:
        return pd.DataFrame(columns=["symbol", "trade_date", "timestamp", "open", "high", "low", "close", "volume"])

    df = bars_df.copy()
    df["symbol"] = df["symbol"].astype(str).str.upper()
    ts_utc = pd.to_datetime(df["timestamp"], utc=True)
    ts_local = ts_utc.dt.tz_convert(tz_name)
    start_h, start_m = _parse_hhmm(start_hm)
    end_h, end_m = _parse_hhmm(end_hm)
    start_min = start_h * 60 + start_m
    end_min = end_h * 60 + end_m
    mins = ts_local.dt.hour * 60 + ts_local.dt.minute

    mask = (mins >= start_min) & (mins < end_min)
    out = df.loc[mask].copy()
    out["trade_date"] = ts_local.loc[mask].dt.strftime("%Y-%m-%d")
    return out


def compute_prev_close_map(
    daily_bars_df: pd.DataFrame,
    target_dates: Iterable[str],
) -> dict[tuple[str, str], float]:
    """Map (symbol, trade_date) -> most recent regular close strictly prior to trade_date."""
    if daily_bars_df.empty:
        return {}

    targets = sorted(set(str(d) for d in target_dates))
    df = daily_bars_df.copy()
    df["symbol"] = df["symbol"].astype(str).str.upper()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values(["symbol", "trade_date"]).reset_index(drop=True)

    prev_map: dict[tuple[str, str], float] = {}
    for sym, grp in df.groupby("symbol", sort=False):
        dates = grp["trade_date"].tolist()
        closes = grp["close"].astype(float).tolist()
        idx = 0
        last_close: float | None = None
        for t_date in targets:
            while idx < len(dates) and dates[idx] < t_date:
                if closes[idx] > 0:
                    last_close = closes[idx]
                idx += 1
            if last_close is not None and last_close > 0:
                prev_map[(sym, t_date)] = last_close
    return prev_map


def _normalize_float_result(raw: float | tuple[float | None, str] | None) -> tuple[float | None, str | None]:
    if isinstance(raw, tuple):
        return raw[0], raw[1]
    return raw, None


def find_premarket_gappers(
    daily_bars_df: pd.DataFrame,
    intraday_bars_df: pd.DataFrame,
    float_lookup: Callable[[str], float | tuple[float | None, str] | None],
    cfg: PremarketScannerConfig,
    tz_name: str = "America/New_York",
    target_dates: Iterable[str] | None = None,
    source: str | None = None,
) -> list[PremarketScanRow]:
    """Identify stocks whose premarket high hit >= min_gain_pct above prior close, even if dumped red."""
    pm = filter_premarket_bars(
        intraday_bars_df,
        tz_name=tz_name,
        start_hm=cfg.premarket_start_et,
        end_hm=cfg.premarket_end_et,
    )
    if pm.empty:
        return []

    if target_dates is not None:
        target_set = set(str(d) for d in target_dates)
        pm = pm[pm["trade_date"].isin(target_set)]
    if pm.empty:
        return []

    dates_present = sorted(pm["trade_date"].unique().tolist())
    prev_close_map = compute_prev_close_map(daily_bars_df, dates_present)
    if not prev_close_map:
        return []

    agg = (
        pm.groupby(["trade_date", "symbol"], as_index=False)
        .agg(
            premarket_high=("high", "max"),
            premarket_volume=("volume", "sum"),
        )
    )

    survivors: list[tuple[str, str, float, float, float, int]] = []
    for row in agg.itertuples(index=False):
        key = (row.symbol, row.trade_date)
        prev_close = prev_close_map.get(key)
        if prev_close is None or prev_close <= 0:
            continue
        pm_high = float(row.premarket_high)
        pm_vol = int(row.premarket_volume)
        gain_pct = ((pm_high - prev_close) / prev_close) * 100.0
        if gain_pct >= cfg.min_gain_pct and pm_vol >= cfg.min_premarket_volume:
            survivors.append((row.trade_date, row.symbol, prev_close, pm_high, gain_pct, pm_vol))

    if not survivors:
        return []

    float_cache: dict[str, tuple[float | None, str | None]] = {}
    base_source = source or f"alpaca_{cfg.feed.lower()}"
    results: list[PremarketScanRow] = []

    for trade_date, symbol, prev_close, pm_high, gain_pct, pm_vol in survivors:
        if symbol not in float_cache:
            float_cache[symbol] = _normalize_float_result(float_lookup(symbol))
        fl_shares, fl_provider = float_cache[symbol]
        fl_tier = classify_premarket_float_tier(fl_shares, max_float_shares=cfg.max_float_shares)
        if fl_tier is None:
            # Massive and EDGAR can lag recent reverse splits (e.g. GMEX 940M vs 19k; NWGL 132M vs 147k),
            # so never drop a runner based solely on fallback providers exceeding max_float_shares.
            if fl_provider in {"massive", "edgar"}:
                fl_tier = FloatTier.UNKNOWN
            else:
                continue

        row_source = f"{base_source}+{fl_provider}" if fl_provider else base_source
        results.append(
            PremarketScanRow(
                trade_date=trade_date,
                symbol=symbol,
                prev_close=round(prev_close, 6),
                premarket_high=round(pm_high, 6),
                premarket_gain_pct=round(gain_pct, 2),
                premarket_volume=pm_vol,
                float_shares=fl_shares,
                float_tier=fl_tier,
                source=row_source,
            )
        )

    results.sort(key=lambda r: (r.trade_date, -r.premarket_gain_pct, -r.premarket_volume, r.symbol))
    return results


def save_premarket_scan_csv(rows: list[PremarketScanRow], out_path: Path) -> Path:
    """Save scan rows to CSV, always emitting headers even when zero symbols matched."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if rows:
        df = pd.DataFrame([r.model_dump(mode="json") for r in rows])[PREMARKET_SCAN_COLUMNS]
    else:
        df = pd.DataFrame(columns=PREMARKET_SCAN_COLUMNS)
    df.to_csv(out_path, index=False)
    return out_path


def _parse_iso_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def _premarket_window_utc(
    trade_date: date,
    cfg: PremarketScannerConfig,
    tz_name: str,
) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    utc = ZoneInfo("UTC")
    sh, sm = _parse_hhmm(cfg.premarket_start_et)
    eh, em = _parse_hhmm(cfg.premarket_end_et)
    start_et = datetime(trade_date.year, trade_date.month, trade_date.day, sh, sm, tzinfo=tz)
    end_et = datetime(trade_date.year, trade_date.month, trade_date.day, eh, em, tzinfo=tz)
    return start_et.astimezone(utc), end_et.astimezone(utc)


class PremarketScanner:
    """Fetches Alpaca SIP premarket 30m bars (no daily prefilter) + yfinance/Massive/SEC EDGAR."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _require_alpaca_clients(self):
        api_key = self.config.secrets.alpaca_api_key
        secret_key = self.config.secrets.alpaca_secret_key
        if not api_key or not secret_key:
            raise RuntimeError(
                "ALPACA_API_KEY and ALPACA_SECRET_KEY are required for premarket scanning."
            )
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.trading.client import TradingClient

        trading = TradingClient(
            api_key.get_secret_value(),
            secret_key.get_secret_value(),
            paper=self.config.secrets.alpaca_paper,
        )
        data_client = StockHistoricalDataClient(
            api_key.get_secret_value(),
            secret_key.get_secret_value(),
        )
        return trading, data_client

    def _resolve_feed(self):
        from alpaca.data.enums import DataFeed

        feed_name = self.config.premarket_scanner.feed.lower().strip()
        return DataFeed(feed_name)

    def fetch_trading_days(self, trading_client, start_date: str, end_date: str) -> list[str]:
        from alpaca.trading.requests import GetCalendarRequest

        cal = trading_client.get_calendar(
            GetCalendarRequest(start=_parse_iso_date(start_date), end=_parse_iso_date(end_date))
        )
        return sorted(str(day.date) for day in cal)

    def fetch_universe_symbols(self, trading_client) -> list[str]:
        from alpaca.trading.enums import AssetClass, AssetStatus
        from alpaca.trading.requests import GetAssetsRequest

        assets = trading_client.get_all_assets(
            GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY)
        )
        return sorted(
            {
                a.symbol.upper()
                for a in assets
                if a.tradable and a.symbol.isalpha() and len(a.symbol) <= 5
            }
        )

    def fetch_daily_bars(
        self,
        data_client,
        symbols: list[str],
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        from alpaca.data.enums import Adjustment
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame

        cfg = self.config.premarket_scanner
        feed = self._resolve_feed()
        padded_start = _parse_iso_date(start_date) - timedelta(days=7)
        # Only need regular closes strictly prior to end_date (also avoids Alpaca's 15m recent-SIP block)
        prev_day_end = _parse_iso_date(end_date) - timedelta(days=1)
        tz = ZoneInfo(self.config.timezone)
        utc = timezone.utc
        start_utc = datetime(padded_start.year, padded_start.month, padded_start.day, 0, 0, tzinfo=tz).astimezone(utc)
        raw_end_utc = datetime(prev_day_end.year, prev_day_end.month, prev_day_end.day, 23, 59, 59, tzinfo=tz).astimezone(utc)
        safe_now_utc = datetime.now(utc) - timedelta(minutes=20)
        end_utc = min(raw_end_utc, safe_now_utc)
        if end_utc <= start_utc:
            return pd.DataFrame(columns=["symbol", "trade_date", "close"])

        frames: list[pd.DataFrame] = []
        for idx in range(0, len(symbols), cfg.daily_batch_size):
            batch = symbols[idx : idx + cfg.daily_batch_size]
            req = StockBarsRequest(
                symbol_or_symbols=batch,
                timeframe=TimeFrame.Day,
                start=start_utc,
                end=end_utc,
                adjustment=Adjustment.SPLIT,
                feed=feed,
            )
            bars = data_client.get_stock_bars(req).df
            if bars is None or bars.empty:
                continue
            df = bars.reset_index()
            df["trade_date"] = pd.to_datetime(df["timestamp"], utc=True).dt.tz_convert(self.config.timezone).dt.strftime("%Y-%m-%d")
            frames.append(df[["symbol", "trade_date", "close"]])

        if not frames:
            return pd.DataFrame(columns=["symbol", "trade_date", "close"])
        return pd.concat(frames, ignore_index=True)

    def fetch_premarket_bars(
        self,
        data_client,
        symbols: list[str],
        trade_date: str,
    ) -> pd.DataFrame:
        from alpaca.data.enums import Adjustment
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        cfg = self.config.premarket_scanner
        feed = self._resolve_feed()
        start_utc, end_utc = _premarket_window_utc(
            _parse_iso_date(trade_date), cfg, self.config.timezone
        )
        # Subtract 1s so an inclusive endpoint never requests the 09:30 RTH bar,
        # and cap at now-20m so Alpaca's free historical SIP never errors on recent bars.
        safe_now_utc = datetime.now(timezone.utc) - timedelta(minutes=20)
        query_end_utc = min(end_utc - timedelta(seconds=1), safe_now_utc)
        if query_end_utc <= start_utc:
            return pd.DataFrame(columns=["symbol", "timestamp", "open", "high", "low", "close", "volume"])
        tf = TimeFrame(cfg.bar_minutes, TimeFrameUnit.Minute)

        frames: list[pd.DataFrame] = []
        for idx in range(0, len(symbols), cfg.intraday_batch_size):
            batch = symbols[idx : idx + cfg.intraday_batch_size]
            req = StockBarsRequest(
                symbol_or_symbols=batch,
                timeframe=tf,
                start=start_utc,
                end=query_end_utc,
                adjustment=Adjustment.SPLIT,
                feed=feed,
            )
            bars = data_client.get_stock_bars(req).df
            if bars is None or bars.empty:
                continue
            df = bars.reset_index()
            frames.append(df[["symbol", "timestamp", "open", "high", "low", "close", "volume"]])

        if not frames:
            return pd.DataFrame(columns=["symbol", "timestamp", "open", "high", "low", "close", "volume"])
        return pd.concat(frames, ignore_index=True)

    def scan(
        self,
        start_date: str,
        end_date: str | None = None,
        symbols: list[str] | None = None,
    ) -> list[PremarketScanRow]:
        """Scan one or more dates for premarket high >= min_gain_pct above prior regular close."""
        end_str = end_date or start_date
        trading_client, data_client = self._require_alpaca_clients()
        trading_days = self.fetch_trading_days(trading_client, start_date, end_str)
        if not trading_days:
            return []

        universe = [s.upper() for s in symbols] if symbols else self.fetch_universe_symbols(trading_client)
        if not universe:
            return []

        daily_df = self.fetch_daily_bars(data_client, universe, trading_days[0], trading_days[-1])
        intraday_frames: list[pd.DataFrame] = []
        for dt in trading_days:
            pm_df = self.fetch_premarket_bars(data_client, universe, dt)
            if not pm_df.empty:
                intraday_frames.append(pm_df)

        if not intraday_frames:
            return []
        intraday_df = pd.concat(intraday_frames, ignore_index=True)

        cfg = self.config.premarket_scanner
        massive_key = (
            self.config.secrets.massive_api_key.get_secret_value()
            if self.config.secrets.massive_api_key
            else None
        )
        sec_user_agent = self.config.secrets.sec_user_agent or cfg.sec_user_agent
        # Pre-compute surviving symbols so Massive fallback runs in ONE batch call if needed
        pm_filtered = filter_premarket_bars(
            intraday_df,
            tz_name=self.config.timezone,
            start_hm=cfg.premarket_start_et,
            end_hm=cfg.premarket_end_et,
        )
        pm_filtered = pm_filtered[pm_filtered["trade_date"].isin(set(trading_days))]
        prev_map = compute_prev_close_map(daily_df, trading_days)
        survivor_symbols: list[str] = []
        if not pm_filtered.empty and prev_map:
            agg = pm_filtered.groupby(["trade_date", "symbol"], as_index=False).agg(
                premarket_high=("high", "max"),
                premarket_volume=("volume", "sum"),
            )
            for row in agg.itertuples(index=False):
                pc = prev_map.get((row.symbol, row.trade_date))
                if pc and pc > 0 and ((float(row.premarket_high) - pc) / pc) * 100.0 >= cfg.min_gain_pct and int(row.premarket_volume) >= cfg.min_premarket_volume:
                    survivor_symbols.append(row.symbol)

        massive_cache: list[dict[str, float]] = []
        edgar_cik_cache: list[dict[str, str]] = []

        def _get_massive_map() -> dict[str, float]:
            if not massive_cache:
                if massive_key and survivor_symbols:
                    massive_cache.append(
                        fetch_massive_free_float_map(survivor_symbols, api_key=massive_key)
                    )
                else:
                    massive_cache.append({})
            return massive_cache[0]

        def _get_cik_map() -> dict[str, str]:
            if not edgar_cik_cache:
                edgar_cik_cache.append(fetch_sec_ticker_cik_map(sec_user_agent))
            return edgar_cik_cache[0]

        def _float_lookup(sym: str) -> tuple[float | None, str]:
            for prov in cfg.float_providers:
                p_low = prov.lower()
                kwargs: dict[str, Any] = {
                    "providers": (prov,),
                    "sec_user_agent": sec_user_agent,
                    "yfinance_delay_sec": cfg.yfinance_delay_sec if p_low == "yfinance" else 0.0,
                }
                if p_low == "massive":
                    kwargs["massive_float_map"] = _get_massive_map()
                elif p_low == "edgar":
                    kwargs["edgar_cik_map"] = _get_cik_map()
                val, provider = lookup_float_with_source(sym, **kwargs)
                if val is not None:
                    return val, provider
            return None, "unknown"

        return find_premarket_gappers(
            daily_bars_df=daily_df,
            intraday_bars_df=intraday_df,
            float_lookup=_float_lookup,
            cfg=cfg,
            tz_name=self.config.timezone,
            target_dates=trading_days,
        )
