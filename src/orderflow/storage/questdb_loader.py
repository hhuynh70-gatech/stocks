"""QuestDB integration for Stage 1 time-series learning & SQL/ASOF JOIN querying.

Uses QuestDB's HTTP `/exec` endpoint for DDL/queries and InfluxDB Line Protocol (ILP)
over TCP socket (port 9009) or `questdb` Python sender for high-speed ingestion.
Exact nanosecond event timestamps are preserved in `ts_event_ns` (`LONG`) alongside
QuestDB's designated `ts` (`TIMESTAMP`) column for `SAMPLE BY` and `ASOF JOIN`.
"""

from __future__ import annotations

import math
import socket
from typing import Any

import pandas as pd
import requests

from orderflow.config import SecretsConfig

TICKS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS tbbo_ticks (
    symbol SYMBOL CAPACITY 4096 CACHE,
    trade_date SYMBOL CAPACITY 1024 CACHE,
    side SYMBOL CAPACITY 8 CACHE,
    inferred_side SYMBOL CAPACITY 8 CACHE,
    price DOUBLE,
    size LONG,
    bid_px DOUBLE,
    ask_px DOUBLE,
    bid_sz LONG,
    ask_sz LONG,
    spread_bps DOUBLE,
    ts_event_ns LONG,
    ts TIMESTAMP
) TIMESTAMP(ts) PARTITION BY DAY WAL;
"""

STATES_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS market_states (
    symbol SYMBOL CAPACITY 4096 CACHE,
    trade_date SYMBOL CAPACITY 1024 CACHE,
    detector_id SYMBOL CAPACITY 64 CACHE,
    state_label SYMBOL CAPACITY 64 CACHE,
    bar_index LONG,
    open_price DOUBLE,
    high_price DOUBLE,
    low_price DOUBLE,
    close_price DOUBLE,
    volume LONG,
    buy_volume LONG,
    sell_volume LONG,
    trade_count LONG,
    orderflow_score DOUBLE,
    cvd DOUBLE,
    delta_ratio DOUBLE,
    aggression_imbalance DOUBLE,
    sweep_imbalance DOUBLE,
    trade_velocity DOUBLE,
    avg_spread_bps DOUBLE,
    start_ns LONG,
    end_ns LONG,
    ts TIMESTAMP
) TIMESTAMP(ts) PARTITION BY DAY WAL;
"""


def _escape_ilp_tag(val: str) -> str:
    return str(val).replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")


def _build_ilp_line(
    table: str,
    tags: dict[str, str],
    int_fields: dict[str, int],
    float_fields: dict[str, float],
    ts_ns: int,
) -> str:
    """Format an ILP line, omitting non-finite float fields so QuestDB stores NULL cleanly."""
    tag_part = ",".join(f"{k}={_escape_ilp_tag(v)}" for k, v in tags.items())
    fields: list[str] = [f"{k}={int(v)}i" for k, v in int_fields.items()]
    for k, v in float_fields.items():
        if v is not None:
            fv = float(v)
            if math.isfinite(fv):
                fields.append(f"{k}={fv}")
    field_part = ",".join(fields)
    return f"{table},{tag_part} {field_part} {int(ts_ns)}\n"


class QuestDBClient:
    """Lightweight QuestDB client using REST SQL + ILP TCP sockets."""

    def __init__(self, secrets: SecretsConfig, timeout_sec: float = 10.0) -> None:
        self.host = secrets.questdb_host
        self.http_port = secrets.questdb_http_port
        self.ilp_port = secrets.questdb_ilp_port
        self.timeout_sec = timeout_sec

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.http_port}"

    def health_detail(self) -> tuple[bool, str]:
        try:
            resp = requests.get(f"{self.base_url}/exec", params={"query": "SELECT 1"}, timeout=2.0)
            if resp.status_code == 200:
                return True, "ok"
            return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
        except requests.RequestException as exc:
            return False, str(exc)

    def health_check(self) -> bool:
        ok, _ = self.health_detail()
        return ok

    def execute_sql(self, sql: str) -> dict[str, Any]:
        resp = requests.get(
            f"{self.base_url}/exec",
            params={"query": sql},
            timeout=self.timeout_sec,
        )
        resp.raise_for_status()
        return resp.json()

    def query_df(self, sql: str) -> pd.DataFrame:
        payload = self.execute_sql(sql)
        cols = [c["name"] for c in payload.get("columns", [])]
        rows = payload.get("dataset", [])
        return pd.DataFrame(rows, columns=cols)

    def ensure_schema(self) -> None:
        self.execute_sql(TICKS_TABLE_DDL)
        self.execute_sql(STATES_TABLE_DDL)

    def ingest_ticks_ilp(
        self,
        ticks_df: pd.DataFrame,
        symbol: str,
        trade_date: str,
        batch_size: int = 5000,
    ) -> int:
        """Stream normalized tbbo ticks into QuestDB via ILP over TCP."""
        if ticks_df.empty:
            return 0
        self.ensure_schema()
        lines: list[str] = []

        for row in ticks_df.itertuples(index=False):
            side_tag = str(getattr(row, "side", "N"))
            inf_tag = str(getattr(row, "inferred_side", side_tag))
            ts_ns = int(row.ts_event_ns)
            line = _build_ilp_line(
                table="tbbo_ticks",
                tags={
                    "symbol": symbol,
                    "trade_date": trade_date,
                    "side": side_tag,
                    "inferred_side": inf_tag,
                },
                int_fields={
                    "size": int(row.size),
                    "bid_sz": int(row.bid_sz),
                    "ask_sz": int(row.ask_sz),
                    "ts_event_ns": ts_ns,
                },
                float_fields={
                    "price": float(row.price),
                    "bid_px": float(row.bid_px),
                    "ask_px": float(row.ask_px),
                    "spread_bps": float(row.spread_bps),
                },
                ts_ns=ts_ns,
            )
            lines.append(line)

        return self._send_ilp_lines(lines, batch_size=batch_size)

    def ingest_states_ilp(self, states_df: pd.DataFrame, batch_size: int = 2000) -> int:
        """Stream computed market state segments + order flow scores into QuestDB."""
        if states_df.empty:
            return 0
        self.ensure_schema()
        lines: list[str] = []
        for row in states_df.itertuples(index=False):
            ts_ns = int(row.end_ns)
            line = _build_ilp_line(
                table="market_states",
                tags={
                    "symbol": str(row.symbol),
                    "trade_date": str(row.trade_date),
                    "detector_id": str(row.detector_id),
                    "state_label": str(row.state_label),
                },
                int_fields={
                    "bar_index": int(row.bar_index),
                    "volume": int(row.volume),
                    "buy_volume": int(row.buy_volume),
                    "sell_volume": int(row.sell_volume),
                    "trade_count": int(row.trade_count),
                    "start_ns": int(row.start_ns),
                    "end_ns": ts_ns,
                },
                float_fields={
                    "open_price": float(row.open_price),
                    "high_price": float(row.high_price),
                    "low_price": float(row.low_price),
                    "close_price": float(row.close_price),
                    "orderflow_score": float(row.orderflow_score),
                    "cvd": float(row.cvd),
                    "delta_ratio": float(row.delta_ratio),
                    "aggression_imbalance": float(row.aggression_imbalance),
                    "sweep_imbalance": float(row.sweep_imbalance),
                    "trade_velocity": float(row.trade_velocity),
                    "avg_spread_bps": float(row.avg_spread_bps),
                },
                ts_ns=ts_ns,
            )
            lines.append(line)

        return self._send_ilp_lines(lines, batch_size=batch_size)

    def _send_ilp_lines(self, lines: list[str], batch_size: int) -> int:
        total = 0
        with socket.create_connection((self.host, self.ilp_port), timeout=self.timeout_sec) as sock:
            for idx in range(0, len(lines), batch_size):
                chunk = "".join(lines[idx : idx + batch_size]).encode("utf-8")
                sock.sendall(chunk)
                total += len(lines[idx : idx + batch_size])
        return total

    def sample_asof_query(self, symbol: str, trade_date: str, detector_id: str = "rule_1m") -> str:
        """Return an educational ASOF JOIN query pairing each tick with its active state."""
        return (
            "SELECT t.ts, t.price, t.size, t.inferred_side, "
            "s.state_label, s.orderflow_score "
            f"FROM (SELECT * FROM tbbo_ticks WHERE symbol = '{symbol}' AND trade_date = '{trade_date}') t "
            f"ASOF JOIN (SELECT * FROM market_states WHERE symbol = '{symbol}' "
            f"AND trade_date = '{trade_date}' AND detector_id = '{detector_id}') s "
            "ON (symbol) "
            "LIMIT 200;"
        )
