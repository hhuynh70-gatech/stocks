"""Google Sheets upsert sync for daily premarket scan rows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from orderflow.config import SecretsConfig
from orderflow.data.premarket_scanner import PREMARKET_SCAN_COLUMNS
from orderflow.models import PremarketScanRow

SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def _row_to_sheet_dict(row: PremarketScanRow) -> dict[str, Any]:
    data = row.model_dump(mode="json")
    if data.get("float_shares") is None:
        data["float_shares"] = ""
    return data


def merge_sheet_rows(
    existing_records: list[dict[str, Any]],
    new_rows: list[PremarketScanRow],
    headers: list[str] | None = None,
) -> list[list[Any]]:
    """Upsert scan rows by (trade_date, symbol) and return a full 2D sheet matrix."""
    cols = headers or PREMARKET_SCAN_COLUMNS
    merged: dict[tuple[str, str], dict[str, Any]] = {}

    for rec in existing_records:
        dt = str(rec.get("trade_date") or "").strip()
        sym = str(rec.get("symbol") or "").strip().upper()
        if not dt or not sym:
            continue
        normalized = dict(rec)
        normalized["trade_date"] = dt
        normalized["symbol"] = sym
        merged[(dt, sym)] = normalized

    for row in new_rows:
        dt = row.trade_date.strip()
        sym = row.symbol.strip().upper()
        data = _row_to_sheet_dict(row)
        data["trade_date"] = dt
        data["symbol"] = sym
        merged[(dt, sym)] = data

    def _sort_key(item: tuple[tuple[str, str], dict[str, Any]]) -> tuple[int, float, str]:
        (dt, sym), rec = item
        try:
            gain = float(rec.get("premarket_gain_pct") or 0.0)
        except (TypeError, ValueError):
            gain = 0.0
        # Newest date first; biggest gainers first within each day; symbol ascending for ties
        date_ordinal = int(dt.replace("-", "")) if dt.replace("-", "").isdigit() else 0
        return (-date_ordinal, -gain, sym)

    ordered = sorted(merged.items(), key=_sort_key)
    values: list[list[Any]] = [list(cols)]
    for _, rec in ordered:
        values.append([rec.get(col, "") if rec.get(col, "") is not None else "" for col in cols])
    return values


def _load_service_account_info(raw_or_path: str) -> dict[str, Any]:
    text = raw_or_path.strip()
    if text.startswith("{"):
        return json.loads(text)
    path = Path(text).expanduser()
    if not path.exists():
        raise FileNotFoundError(
            "GOOGLE_SERVICE_ACCOUNT_JSON must be a raw JSON string or an existing file path."
        )
    return json.loads(path.read_text(encoding="utf-8"))


class GoogleSheetsClient:
    """Thin gspread wrapper that upserts premarket scan rows into one rolling worksheet."""

    def __init__(
        self,
        sheet_id: str,
        service_account_json: str,
        spreadsheet_obj: Any | None = None,
    ) -> None:
        self.sheet_id = sheet_id
        self._service_account_json = service_account_json
        self._spreadsheet = spreadsheet_obj

    @classmethod
    def from_secrets(cls, secrets: SecretsConfig) -> GoogleSheetsClient:
        if not secrets.google_sheet_id or not secrets.google_service_account_json:
            raise RuntimeError(
                "GOOGLE_SHEET_ID and GOOGLE_SERVICE_ACCOUNT_JSON are required for --write-sheet."
            )
        return cls(
            sheet_id=secrets.google_sheet_id,
            service_account_json=secrets.google_service_account_json.get_secret_value(),
        )

    def _open_spreadsheet(self):
        if self._spreadsheet is not None:
            return self._spreadsheet
        try:
            import gspread
            from google.oauth2.service_account import Credentials
        except ImportError as exc:
            raise RuntimeError(
                "Google Sheets dependencies missing. Install with `uv sync --extra sheets` or `pip install '.[sheets]'`."
            ) from exc

        info = _load_service_account_info(self._service_account_json)
        creds = Credentials.from_service_account_info(info, scopes=SHEETS_SCOPES)
        client = gspread.authorize(creds)
        self._spreadsheet = client.open_by_key(self.sheet_id)
        return self._spreadsheet

    def _get_or_create_worksheet(self, spreadsheet: Any, tab_name: str):
        try:
            return spreadsheet.worksheet(tab_name)
        except Exception:
            return spreadsheet.add_worksheet(title=tab_name, rows=1000, cols=len(PREMARKET_SCAN_COLUMNS))

    def upsert_scan_rows(
        self,
        rows: list[PremarketScanRow],
        tab_name: str = "premarket_scans",
    ) -> int:
        """Upsert rows by (trade_date, symbol) into `tab_name`. Returns total data rows in sheet."""
        spreadsheet = self._open_spreadsheet()
        ws = self._get_or_create_worksheet(spreadsheet, tab_name)
        existing = ws.get_all_records() if hasattr(ws, "get_all_records") else []
        matrix = merge_sheet_rows(existing, rows, headers=PREMARKET_SCAN_COLUMNS)
        ws.clear()
        ws.update(matrix, value_input_option="USER_ENTERED")
        return max(len(matrix) - 1, 0)
