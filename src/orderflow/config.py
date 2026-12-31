"""Configuration and secret management for OrderFlow Research.

Loads secrets strictly from environment variables / `.env` (gitignored) and
non-secret parameters from YAML config files under `config/`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr


def _parse_dotenv(dotenv_path: Path) -> dict[str, str]:
    """Parse a .env file without external dependencies."""
    parsed: dict[str, str] = {}
    if not dotenv_path.exists():
        return parsed
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            parsed[key] = value
    return parsed


class SecretsConfig(BaseModel):
    """API keys and connection credentials wrapped in SecretStr."""

    databento_api_key: SecretStr | None = None
    alpaca_api_key: SecretStr | None = None
    alpaca_secret_key: SecretStr | None = None
    alpaca_paper: bool = True
    fmp_api_key: SecretStr | None = None
    massive_api_key: SecretStr | None = None
    google_service_account_json: SecretStr | None = None
    google_sheet_id: str | None = None
    sec_user_agent: str | None = None
    questdb_host: str = "127.0.0.1"
    questdb_http_port: int = 9000
    questdb_ilp_port: int = 9009
    questdb_pg_port: int = 8812

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> SecretsConfig:
        file_vars = _parse_dotenv(env_file) if env_file else {}

        def get(name: str, default: str | None = None) -> str | None:
            val = os.environ.get(name)
            if val is None or val == "":
                val = file_vars.get(name, default)
            return val if val != "" else default

        def secret(name: str) -> SecretStr | None:
            val = get(name)
            return SecretStr(val) if val else None

        return cls(
            databento_api_key=secret("DATABENTO_API_KEY"),
            alpaca_api_key=secret("ALPACA_API_KEY"),
            alpaca_secret_key=secret("ALPACA_SECRET_KEY"),
            alpaca_paper=(get("ALPACA_PAPER", "true") or "true").lower() == "true",
            fmp_api_key=secret("FMP_API_KEY"),
            massive_api_key=secret("MASSIVE_API_KEY"),
            google_service_account_json=secret("GOOGLE_SERVICE_ACCOUNT_JSON"),
            google_sheet_id=get("GOOGLE_SHEET_ID"),
            sec_user_agent=get("SEC_USER_AGENT"),
            questdb_host=get("QUESTDB_HOST", "127.0.0.1") or "127.0.0.1",
            questdb_http_port=int(get("QUESTDB_HTTP_PORT", "9000") or "9000"),
            questdb_ilp_port=int(get("QUESTDB_ILP_PORT", "9009") or "9009"),
            questdb_pg_port=int(get("QUESTDB_PG_PORT", "8812") or "8812"),
        )

    def masked_summary(self) -> dict[str, str]:
        """Return safe status summary with secrets masked."""

        def mask(s: SecretStr | None) -> str:
            if not s:
                return "<unset>"
            raw = s.get_secret_value()
            if len(raw) <= 6:
                return "***"
            return f"{raw[:3]}...{raw[-3:]}"

        return {
            "databento_api_key": mask(self.databento_api_key),
            "alpaca_api_key": mask(self.alpaca_api_key),
            "alpaca_secret_key": mask(self.alpaca_secret_key),
            "fmp_api_key": mask(self.fmp_api_key),
            "massive_api_key": mask(self.massive_api_key),
            "google_service_account_json": "<set>" if self.google_service_account_json else "<unset>",
            "google_sheet_id": self.google_sheet_id or "<unset>",
            "questdb": f"{self.questdb_host}:{self.questdb_http_port} (ILP {self.questdb_ilp_port})",
        }


class StorageConfig(BaseModel):
    raw_dbn_dir: Path = Path("data/raw/dbn")
    parquet_ticks_dir: Path = Path("data/parquet/ticks")
    parquet_daily_dir: Path = Path("data/parquet/daily")
    processed_dir: Path = Path("data/processed")
    manifest_db_path: Path = Path("data/manifest.sqlite")

    def resolve_against(self, root: Path) -> StorageConfig:
        return StorageConfig(
            raw_dbn_dir=root / self.raw_dbn_dir,
            parquet_ticks_dir=root / self.parquet_ticks_dir,
            parquet_daily_dir=root / self.parquet_daily_dir,
            processed_dir=root / self.processed_dir,
            manifest_db_path=root / self.manifest_db_path,
        )

    def ensure_dirs(self) -> None:
        for d in (
            self.raw_dbn_dir,
            self.parquet_ticks_dir,
            self.parquet_daily_dir,
            self.processed_dir,
            self.manifest_db_path.parent,
        ):
            d.mkdir(parents=True, exist_ok=True)


class BudgetConfig(BaseModel):
    require_dry_run_confirmation: bool = True
    max_cost_per_symbol_day_usd: float = 1.50
    max_cost_per_run_usd: float = 10.00
    max_total_spend_usd: float = 50.00
    pilot_days_default: int = 5


class DatabentoConfig(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    dataset: str = "EQUS.MINI"
    datasets: list[str] = Field(
        default_factory=lambda: [
            "ARCX.PILLAR",
            "EDGX.PITCH",
            "XNAS.ITCH",
            "BATS.PITCH",
            "MEMX.MEMOIR",
            "XNYS.PILLAR",
        ]
    )
    schema_name: str = Field(default="tbbo", validation_alias=AliasChoices("schema", "schema_name"))
    stype_in: str = "raw_symbol"
    session_start_et: str = "04:00:00"
    session_end_et: str = "20:00:00"
    budget: BudgetConfig = Field(default_factory=BudgetConfig)

    @property
    def db_schema(self) -> str:
        return self.schema_name

    @property
    def active_datasets(self) -> list[str]:
        return self.datasets if self.datasets else [self.dataset]

    @property
    def bundle_name(self) -> str:
        ds = self.active_datasets
        return ds[0] if len(ds) == 1 else "US_LIT_MERGED"


class GainTiersConfig(BaseModel):
    tier_1: float = 70.0
    tier_2: float = 50.0
    tier_3: float = 20.0


class FloatLimitsConfig(BaseModel):
    nano_max_shares: int = 1_000_000
    low_max_shares: int = 20_000_000
    medium_max_shares: int = 100_000_000
    medium_float_min_volume: int = 10_000_000


class ScreenerConfig(BaseModel):
    gain_tiers_pct: GainTiersConfig = Field(default_factory=GainTiersConfig)
    min_price_usd: float = 0.50
    max_price_usd: float = 100.00
    min_daily_volume: int = 500_000
    min_dollar_volume: float = 1_000_000.0
    float_limits: FloatLimitsConfig = Field(default_factory=FloatLimitsConfig)
    max_candidates_per_day: int = 20
    daily_lookback_days: int = 60


class PremarketScannerConfig(BaseModel):
    min_gain_pct: float = 20.0
    min_premarket_volume: int = 50_000
    max_float_shares: float = 100_000_000.0
    premarket_start_et: str = "04:00"
    premarket_end_et: str = "09:30"
    bar_minutes: int = 30
    feed: str = "sip"
    float_providers: list[str] = Field(default_factory=lambda: ["yfinance", "massive", "edgar"])
    sec_user_agent: str = "OrderFlowResearch research@orderflow.local"
    output_dir: str = "data/processed/premarket_scans"
    sheet_tab_name: str = "premarket_scans"
    daily_batch_size: int = 200
    intraday_batch_size: int = 100
    yfinance_delay_sec: float = 1.0


class BarsConfig(BaseModel):
    timeframes: list[str] = Field(default_factory=lambda: ["10s", "1m", "5m", "15m"])
    volume_bar_shares: int = 25_000
    tick_bar_trades: int = 250


class ResearchConfig(BaseModel):
    forward_horizons_sec: list[int] = Field(default_factory=lambda: [60, 300, 900, 1800])
    target_move_pct: float = 5.0
    stop_move_pct: float = 3.0


class OrderFlowScoreWeights(BaseModel):
    delta_ratio: float = 0.35
    cvd_slope: float = 0.20
    aggression_imbalance: float = 0.20
    sweep_imbalance: float = 0.15
    velocity_zscore: float = 0.10


class RuleStatesConfig(BaseModel):
    ema_fast: int = 5
    ema_slow: int = 15
    uptrend_min_slope_pct: float = 0.15
    downtrend_max_slope_pct: float = -0.15
    consolidation_max_range_pct: float = 1.2
    parabolic_min_bar_gain_pct: float = 3.0


class UnsupervisedStatesConfig(BaseModel):
    enabled: bool = True
    n_regimes: int = 4
    sticky_kappa: float = 2.0
    random_state: int = 42
    features: list[str] = Field(
        default_factory=lambda: [
            "signed_tape_speed",
            "tape_acceleration",
            "flow_trend",
            "price_trend_pct",
            "effort_vs_result",
            "speed_rel",
        ]
    )


class StatesSettings(BaseModel):
    orderflow_weights: OrderFlowScoreWeights = Field(default_factory=OrderFlowScoreWeights)
    rule_states: RuleStatesConfig = Field(default_factory=RuleStatesConfig)
    unsupervised_states: UnsupervisedStatesConfig = Field(
        default_factory=UnsupervisedStatesConfig
    )


class AppConfig(BaseModel):
    project_root: Path
    timezone: str = "America/New_York"
    storage: StorageConfig
    databento: DatabentoConfig
    screener: ScreenerConfig
    premarket_scanner: PremarketScannerConfig = Field(default_factory=PremarketScannerConfig)
    bars: BarsConfig
    research: ResearchConfig
    states: StatesSettings
    secrets: SecretsConfig


def load_config(
    project_root: Path | None = None,
    settings_path: Path | None = None,
    states_path: Path | None = None,
    env_file: Path | None = None,
) -> AppConfig:
    """Load YAML configuration and `.env` secrets relative to `project_root`."""
    root = (project_root or Path.cwd()).resolve()
    s_path = settings_path or (root / "config" / "settings.yaml")
    st_path = states_path or (root / "config" / "states.yaml")
    e_path = env_file or (root / ".env")

    settings_raw: dict[str, Any] = {}
    if s_path.exists():
        settings_raw = yaml.safe_load(s_path.read_text(encoding="utf-8")) or {}

    states_raw: dict[str, Any] = {}
    if st_path.exists():
        states_raw = yaml.safe_load(st_path.read_text(encoding="utf-8")) or {}

    storage = StorageConfig(**(settings_raw.get("storage") or {})).resolve_against(root)
    databento = DatabentoConfig(**(settings_raw.get("databento") or {}))
    screener = ScreenerConfig(**(settings_raw.get("screener") or {}))
    premarket_scanner = PremarketScannerConfig(**(settings_raw.get("premarket_scanner") or {}))
    bars = BarsConfig(**(settings_raw.get("bars") or {}))
    research = ResearchConfig(**(settings_raw.get("research") or {}))

    of_score_raw = states_raw.get("orderflow_score") or {}
    states = StatesSettings(
        orderflow_weights=OrderFlowScoreWeights(**(of_score_raw.get("weights") or {})),
        rule_states=RuleStatesConfig(**(states_raw.get("rule_states") or {})),
        unsupervised_states=UnsupervisedStatesConfig(
            **(states_raw.get("unsupervised_states") or {})
        ),
    )

    project_raw = settings_raw.get("project") or {}
    return AppConfig(
        project_root=root,
        timezone=project_raw.get("timezone", "America/New_York"),
        storage=storage,
        databento=databento,
        screener=screener,
        premarket_scanner=premarket_scanner,
        bars=bars,
        research=research,
        states=states,
        secrets=SecretsConfig.from_env(e_path),
    )
