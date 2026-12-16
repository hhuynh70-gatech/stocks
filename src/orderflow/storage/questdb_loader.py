"""QuestDB integration for Stage 1 time-series learning & SQL/ASOF JOIN querying.

Uses QuestDB's HTTP `/exec` endpoint for DDL/queries and InfluxDB Line Protocol (ILP)
over TCP socket (port 9009) or `questdb` Python sender for high-speed ingestion.
Exact nanosecond event timestamps are preserved in `ts_event_ns` (`LONG`) alongside
QuestDB's designated `ts` (`TIMESTAMP`) column for `SAMPLE BY` and `ASOF JOIN`.
"""

from __future__ import annotations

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

    def health_check(self) -> bool:
        try:
            resp = requests.get(f"{self.base_url}/exec", params={"query": "SELECT 1"}, timeout=2.0)
            return resp.status_code == 200
        except requests.RequestException:
            return False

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
        sym_tag = _escape_ilp_tag(symbol)
        date_tag = _escape_ilp_tag(trade_date)

        for row in ticks_df.itertuples(index=False):
            side_tag = _escape_ilp_tag(getattr(row, "side", "N"))
            inf_tag = _escape_ilp_tag(getattr(row, "inferred_side", side_tag))
            ts_ns = int(row.ts_event_ns)
            line = (
                f"tbbo_ticks,symbol={sym_tag},trade_date={date_tag},"
                f"side={side_tag},inferred_side={inf_tag} "
                f"price={float(row.price)},"
                f"size={int(row.size)}i,"
                f"bid_px={float(row.bid_px)},"
                f"ask_px={float(row.ask_px)},"
                f"bid_sz={int(row.bid_sz)}i,"
                f"ask_sz={int(row.ask_sz)}i,"
                f"spread_bps={float(row.spread_bps)},"
                f"ts_event_ns={ts_ns}i "
                f"{ts_ns}\n"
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
            line = (
                f"market_states,symbol={_escape_ilp_tag(row.symbol)},"
                f"trade_date={_escape_ilp_tag(row.trade_date)},"
                f"detector_id={_escape_ilp_tag(row.detector_id)},"
                f"state_label={_escape_ilp_tag(row.state_label)} "
                f"bar_index={int(row.bar_index)}i,"
                f"open_price={float(row.open_price)},"
                f"high_price={float(row.high_price)},"
                f"low_price={float(row.low_price)},"
                f"close_price={float(row.close_price)},"
                f"volume={int(row.volume)}i,"
                f"buy_volume={int(row.buy_volume)}i,"
                f"sell_volume={int(row.sell_volume)}i,"
                f"trade_count={int(row.trade_count)}i,"
                f"orderflow_score={float(row.orderflow_score)},"
                f"cvd={float(row.cvd)},"
                f"delta_ratio={float(row.delta_ratio)},"
                f"aggression_imbalance={float(row.aggression_imbalance)},"
                f"sweep_imbalance={float(row.sweep_imbalance)},"
                f"trade_velocity={float(row.trade_velocity)},"
                f"avg_spread_bps={float(row.avg_spread_bps)},"
                f"start_ns={int(row.start_ns)}i,"
                f"end_ns={ts_ns}i "
                f"{ts_ns}\n"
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
            "FROM tbbo_ticks t "
            "ASOF JOIN market_states s ON (symbol) "
            f"WHERE t.symbol = '{symbol}' AND t.trade_date = '{trade_date}' "
            f"AND s.detector_id = '{detector_id}' "
            "LIMIT 200;"
        )
