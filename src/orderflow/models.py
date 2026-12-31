"""Canonical data models shared across screening, ingestion, states, and research."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class GainTier(str, Enum):
    TIER_70_PLUS = "70%+"
    TIER_50_PLUS = "50%+"
    TIER_20_PLUS = "20%+"
    MANUAL = "manual"


class FloatTier(str, Enum):
    NANO = "nano_<1M"
    LOW = "low_1M_20M"
    MEDIUM = "medium_20M_100M"
    MEDIUM_HIGH_VOL = "medium_20M_100M_high_vol"
    UNKNOWN = "unknown"


class PremarketScanRow(BaseModel):
    """A premarket spiker row emitted by the 6pm ET premarket scanner."""

    trade_date: str  # YYYY-MM-DD (ET)
    symbol: str
    prev_close: float
    premarket_high: float
    premarket_gain_pct: float
    premarket_volume: int
    float_shares: float | None = None
    float_tier: FloatTier = FloatTier.UNKNOWN
    source: str = "alpaca_sip"


class GapperCandidate(BaseModel):
    """A screened low-float gainer candidate queued for Databento cost check/ingestion."""

    trade_date: str  # YYYY-MM-DD (ET)
    symbol: str
    prev_close: float
    open_price: float
    high_price: float
    close_price: float
    volume: int
    dollar_volume: float = 0.0
    gain_pct: float
    gain_tier: GainTier
    float_shares: float | None = None
    float_tier: FloatTier = FloatTier.UNKNOWN
    priority_rank: int = 999
    source: str = "alpaca"
    notes: str = ""


class CostEstimate(BaseModel):
    """Databento metadata cost check result before any download occurs."""

    symbol: str
    trade_date: str
    dataset: str
    schema_name: str
    estimated_bytes: int
    estimated_cost_usd: float
    already_cached: bool = False
    approved: bool = False
    rejection_reason: str | None = None


class StateSegment(BaseModel):
    """Unified market state + order flow score record across any detector/timeframe."""

    symbol: str
    trade_date: str
    detector_id: str  # e.g., "rule_10s", "rule_1m", "rule_5m", "vol_25000", "hmm_1m"
    bar_index: int
    start_ns: int
    end_ns: int
    state_label: str  # e.g., "uptrending", "downtrending", "consolidating", "regime_2"
    open_price: float
    high_price: float
    low_price: float
    close_price: float
    volume: int
    buy_volume: int
    sell_volume: int
    trade_count: int
    orderflow_score: float = Field(..., ge=-100.0, le=100.0)
    cvd: float
    delta_ratio: float
    aggression_imbalance: float
    sweep_imbalance: float
    trade_velocity: float
    avg_spread_bps: float
    # Forward return / excursion columns keyed by horizon label e.g. "60s", "300s"
    forward_metrics: dict[str, float] = Field(default_factory=dict)
