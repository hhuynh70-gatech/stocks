"""Local SQLite manifest tracking cached Databento downloads and total spend.

Ensures no `(dataset, schema_name, symbol, trade_date)` is ever downloaded twice
and enforces hard cumulative USD spend limits across runs.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    raw_dbn_path TEXT NOT NULL,
    parquet_path TEXT NOT NULL,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    billable_bytes INTEGER NOT NULL DEFAULT 0,
    row_count INTEGER NOT NULL DEFAULT 0,
    downloaded_at_utc TEXT NOT NULL,
    UNIQUE(dataset, schema_name, symbol, trade_date)
);
"""


class DownloadManifest:
    """Persistent local ledger of downloaded Databento symbol-days."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def get_entry(
        self,
        dataset: str,
        schema_name: str,
        symbol: str,
        trade_date: str,
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM downloads
                WHERE dataset = ? AND schema_name = ? AND symbol = ? AND trade_date = ?
                """,
                (dataset, schema_name, symbol.upper(), trade_date),
            ).fetchone()
            return dict(row) if row else None

    def is_cached(
        self,
        dataset: str,
        schema_name: str,
        symbol: str,
        trade_date: str,
        verify_files: bool = True,
    ) -> bool:
        entry = self.get_entry(dataset, schema_name, symbol, trade_date)
        if not entry:
            return False
        if not verify_files:
            return True
        raw_exists = Path(entry["raw_dbn_path"]).exists()
        pq_exists = Path(entry["parquet_path"]).exists()
        return raw_exists or pq_exists

    def record_download(
        self,
        dataset: str,
        schema_name: str,
        symbol: str,
        trade_date: str,
        raw_dbn_path: Path,
        parquet_path: Path,
        estimated_cost_usd: float,
        billable_bytes: int,
        row_count: int,
    ) -> None:
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO downloads (
                    dataset, schema_name, symbol, trade_date,
                    raw_dbn_path, parquet_path, estimated_cost_usd,
                    billable_bytes, row_count, downloaded_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dataset, schema_name, symbol, trade_date) DO UPDATE SET
                    raw_dbn_path = excluded.raw_dbn_path,
                    parquet_path = excluded.parquet_path,
                    estimated_cost_usd = excluded.estimated_cost_usd,
                    billable_bytes = excluded.billable_bytes,
                    row_count = excluded.row_count,
                    downloaded_at_utc = excluded.downloaded_at_utc
                """,
                (
                    dataset,
                    schema_name,
                    symbol.upper(),
                    trade_date,
                    str(raw_dbn_path),
                    str(parquet_path),
                    float(estimated_cost_usd),
                    int(billable_bytes),
                    int(row_count),
                    now_utc,
                ),
            )

    def total_spent_usd(self) -> float:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(estimated_cost_usd), 0.0) AS total FROM downloads"
            ).fetchone()
            return float(row["total"]) if row else 0.0

    def list_downloads(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM downloads ORDER BY trade_date DESC, symbol ASC"
            ).fetchall()
            return [dict(r) for r in rows]
