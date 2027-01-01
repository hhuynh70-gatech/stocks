from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from orderflow.cli import main as cli_main
from orderflow.config import PremarketScannerConfig, SecretsConfig, load_config
from orderflow.data.premarket_scanner import (
    PREMARKET_SCAN_COLUMNS,
    PremarketScanner,
    classify_premarket_float_tier,
    extract_edgar_shares_outstanding,
    fetch_massive_free_float_map,
    filter_premarket_bars,
    find_premarket_gappers,
    lookup_float_with_source,
    save_premarket_scan_csv,
)
from orderflow.models import FloatTier, PremarketScanRow
from orderflow.storage.sheets import GoogleSheetsClient, merge_sheet_rows, select_rows_to_append


class _FakeResponse:
    def __init__(self, status_code: int, payload) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeWorksheet:
    def __init__(self, values: list[list]) -> None:
        self._values = [list(r) for r in values]
        self.cleared = False
        self.updated_values = None
        self.appended_batches: list[list[list]] = []
        self.appended_option = None
        self.appended_table_range = None

    def get_all_values(self) -> list[list]:
        return [list(r) for r in self._values]

    def clear(self) -> None:
        self.cleared = True

    def update(self, values, value_input_option=None) -> None:
        self.updated_values = values

    def append_rows(self, values, value_input_option=None, table_range=None) -> None:
        batch = [list(r) for r in values]
        self.appended_batches.append(batch)
        self.appended_option = value_input_option
        self.appended_table_range = table_range
        self._values.extend(batch)


class _FakeSpreadsheet:
    def __init__(self, ws: _FakeWorksheet, worksheet_error: Exception | None = None) -> None:
        self.ws = ws
        self.worksheet_error = worksheet_error
        self.added_worksheet = False

    def worksheet(self, name: str) -> _FakeWorksheet:
        if self.worksheet_error is not None:
            raise self.worksheet_error
        return self.ws

    def add_worksheet(self, title: str, rows: int, cols: int) -> _FakeWorksheet:
        self.added_worksheet = True
        return self.ws


class TestPremarketScanner(unittest.TestCase):
    def test_project_config_defaults_match_spec(self) -> None:
        root = Path(__file__).resolve().parents[1]
        cfg = load_config(project_root=root)
        pm = cfg.premarket_scanner
        self.assertEqual(pm.min_gain_pct, 20.0)
        self.assertEqual(pm.min_premarket_volume, 50_000)
        self.assertEqual(pm.max_float_shares, 100_000_000.0)
        self.assertEqual(pm.bar_minutes, 30)
        self.assertEqual(pm.feed, "sip")
        self.assertEqual(pm.float_providers, ["yfinance", "massive", "edgar"])

    def test_filter_premarket_bars_excludes_rth_est_and_edt(self) -> None:
        # 2026-12-15 is EST (UTC-5): 04:00 ET = 09:00Z, 09:00 ET = 14:00Z, 09:30 ET = 14:30Z
        # 2026-07-15 is EDT (UTC-4): 04:00 ET = 08:00Z, 09:00 ET = 13:00Z, 09:30 ET = 13:30Z
        bars = pd.DataFrame(
            [
                {"symbol": "AAA", "timestamp": "2026-12-15T08:30:00Z", "open": 1, "high": 9, "low": 1, "close": 1, "volume": 100},
                {"symbol": "AAA", "timestamp": "2026-12-15T09:00:00Z", "open": 1, "high": 2, "low": 1, "close": 1, "volume": 100},
                {"symbol": "AAA", "timestamp": "2026-12-15T14:00:00Z", "open": 1, "high": 2, "low": 1, "close": 1, "volume": 100},
                {"symbol": "AAA", "timestamp": "2026-12-15T14:30:00Z", "open": 1, "high": 99, "low": 1, "close": 99, "volume": 99999},
                {"symbol": "BBB", "timestamp": "2026-07-15T08:00:00Z", "open": 1, "high": 2, "low": 1, "close": 1, "volume": 100},
                {"symbol": "BBB", "timestamp": "2026-07-15T13:00:00Z", "open": 1, "high": 2, "low": 1, "close": 1, "volume": 100},
                {"symbol": "BBB", "timestamp": "2026-07-15T13:30:00Z", "open": 1, "high": 99, "low": 1, "close": 99, "volume": 99999},
            ]
        )
        filtered = filter_premarket_bars(bars)
        self.assertEqual(len(filtered), 4)
        self.assertEqual(float(filtered["high"].max()), 2.0)
        self.assertEqual(sorted(filtered["trade_date"].unique().tolist()), ["2026-07-15", "2026-12-15"])

    def test_captures_spike_then_dump_red_and_applies_filters(self) -> None:
        daily = pd.DataFrame(
            [
                {"symbol": "DUMP", "trade_date": "2026-12-14", "close": 2.00},  # spikes to 2.60 (+30%) then crashes to 1.50
                {"symbol": "MISS", "trade_date": "2026-12-14", "close": 2.00},  # only +19.5%
                {"symbol": "THIN", "trade_date": "2026-12-14", "close": 2.00},  # +50% but volume 49,999
                {"symbol": "BIGF", "trade_date": "2026-12-14", "close": 2.00},  # +50% but float 150M (>100M dropped)
                {"symbol": "UNKN", "trade_date": "2026-12-14", "close": 1.00},  # +45%, unknown float (kept!)
                {"symbol": "MEDF", "trade_date": "2026-12-14", "close": 1.00},  # +25%, float 50M (kept as medium)
                {"symbol": "RTHO", "trade_date": "2026-12-14", "close": 1.00},  # spikes only at 09:30 ET (excluded)
            ]
        )
        intraday = pd.DataFrame(
            [
                # DUMP: 06:00 ET spike +30%, 08:30 ET dumps red below prev close
                {"symbol": "DUMP", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 2.60, "low": 1.9, "close": 2.1, "volume": 40_000},
                {"symbol": "DUMP", "timestamp": "2026-12-15T13:30:00Z", "open": 1.8, "high": 1.8, "low": 1.4, "close": 1.5, "volume": 20_000},
                # MISS: +19.5%
                {"symbol": "MISS", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 2.39, "low": 2.0, "close": 2.3, "volume": 100_000},
                # THIN: vol 49,999
                {"symbol": "THIN", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 3.0, "low": 2.0, "close": 2.9, "volume": 49_999},
                # BIGF: float > 100M
                {"symbol": "BIGF", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 3.0, "low": 2.0, "close": 2.9, "volume": 100_000},
                # UNKN: unknown float
                {"symbol": "UNKN", "timestamp": "2026-12-15T11:00:00Z", "open": 1.0, "high": 1.45, "low": 1.0, "close": 0.9, "volume": 60_000},
                # MEDF: float 50M
                {"symbol": "MEDF", "timestamp": "2026-12-15T11:00:00Z", "open": 1.0, "high": 1.25, "low": 1.0, "close": 1.1, "volume": 50_000},
                # RTHO: 09:30 ET only
                {"symbol": "RTHO", "timestamp": "2026-12-15T14:30:00Z", "open": 1.0, "high": 5.0, "low": 1.0, "close": 5.0, "volume": 500_000},
            ]
        )

        floats = {
            "DUMP": 800_000.0,
            "BIGF": 150_000_000.0,
            "UNKN": None,
            "MEDF": 50_000_000.0,
        }
        calls: list[str] = []

        def fake_lookup(sym: str) -> float | None:
            calls.append(sym)
            return floats.get(sym)

        rows = find_premarket_gappers(
            daily_bars_df=daily,
            intraday_bars_df=intraday,
            float_lookup=fake_lookup,
            cfg=PremarketScannerConfig(),
        )
        by_sym = {r.symbol: r for r in rows}
        self.assertEqual([r.symbol for r in rows], ["UNKN", "DUMP", "MEDF"])
        self.assertEqual(by_sym["DUMP"].premarket_gain_pct, 30.0)
        self.assertEqual(by_sym["DUMP"].premarket_volume, 60_000)
        self.assertEqual(by_sym["DUMP"].float_tier, FloatTier.NANO)
        self.assertEqual(by_sym["UNKN"].float_tier, FloatTier.UNKNOWN)
        self.assertIsNone(by_sym["UNKN"].float_shares)
        self.assertEqual(by_sym["MEDF"].float_tier, FloatTier.MEDIUM)
        # Float lookup must NOT be called for MISS, THIN, or RTHO
        self.assertEqual(sorted(calls), ["BIGF", "DUMP", "MEDF", "UNKN"])

    def test_edgar_and_massive_fallbacks_over_100m_are_kept(self) -> None:
        daily = pd.DataFrame(
            [
                {"symbol": "NWGL", "trade_date": "2026-12-14", "close": 2.00},
                {"symbol": "GMEX", "trade_date": "2026-12-14", "close": 2.00},
                {"symbol": "BIGY", "trade_date": "2026-12-14", "close": 2.00},
            ]
        )
        intraday = pd.DataFrame(
            [
                {"symbol": "NWGL", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 3.0, "low": 2.0, "close": 2.5, "volume": 100_000},
                {"symbol": "GMEX", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 3.0, "low": 2.0, "close": 2.5, "volume": 100_000},
                {"symbol": "BIGY", "timestamp": "2026-12-15T11:00:00Z", "open": 2.0, "high": 3.0, "low": 2.0, "close": 2.5, "volume": 100_000},
            ]
        )

        def fake_lookup(sym: str):
            if sym == "NWGL":
                return (132_425_321.0, "edgar")
            if sym == "GMEX":
                return (940_677_978.0, "massive")
            return (132_425_321.0, "yfinance")

        rows = find_premarket_gappers(
            daily_bars_df=daily,
            intraday_bars_df=intraday,
            float_lookup=fake_lookup,
            cfg=PremarketScannerConfig(),
        )
        by_sym = {r.symbol: r for r in rows}
        self.assertEqual(sorted(by_sym.keys()), ["GMEX", "NWGL"])
        self.assertEqual(by_sym["NWGL"].float_tier, FloatTier.UNKNOWN)
        self.assertEqual(by_sym["NWGL"].source, "alpaca_sip+edgar")
        self.assertEqual(by_sym["GMEX"].float_tier, FloatTier.UNKNOWN)
        self.assertEqual(by_sym["GMEX"].source, "alpaca_sip+massive")

    def test_fetch_massive_free_float_map_uses_bearer_batch(self) -> None:
        captured: dict = {}

        def fake_get(url: str, params=None, headers=None, timeout=None):
            captured["url"] = url
            captured["params"] = params
            captured["headers"] = headers
            return _FakeResponse(
                200,
                {
                    "status": "OK",
                    "results": [
                        {"ticker": "PPCB", "free_float": 706625},
                        {"ticker": "SNSC", "free_float": 9182250},
                    ],
                },
            )

        out = fetch_massive_free_float_map(["ppcb", "snsc"], api_key="secret-k", http_get=fake_get)
        self.assertEqual(out, {"PPCB": 706625.0, "SNSC": 9182250.0})
        self.assertEqual(captured["url"], "https://api.massive.com/stocks/vX/float")
        self.assertEqual(captured["params"]["ticker.any_of"], "PPCB,SNSC")
        self.assertNotIn("apiKey", captured["params"])
        self.assertEqual(captured["headers"]["Authorization"], "Bearer secret-k")

    def test_float_tier_classification(self) -> None:
        self.assertEqual(classify_premarket_float_tier(None), FloatTier.UNKNOWN)
        self.assertEqual(classify_premarket_float_tier(500_000), FloatTier.NANO)
        self.assertEqual(classify_premarket_float_tier(10_000_000), FloatTier.LOW)
        self.assertEqual(classify_premarket_float_tier(50_000_000), FloatTier.MEDIUM)
        self.assertEqual(classify_premarket_float_tier(100_000_000), FloatTier.MEDIUM)
        self.assertIsNone(classify_premarket_float_tier(100_000_001))

    def test_extract_edgar_shares_outstanding(self) -> None:
        dei_payload = {
            "facts": {
                "dei": {
                    "EntityCommonStockSharesOutstanding": {
                        "units": {
                            "shares": [
                                {"end": "2026-06-30", "filed": "2026-08-01", "val": 1_000_000},
                                {"end": "2026-09-30", "filed": "2026-11-01", "val": 1_500_000},
                                {"end": "2026-09-30", "filed": "2026-11-15", "val": 1_600_000},
                            ]
                        }
                    }
                },
                "us-gaap": {
                    "CommonStockSharesOutstanding": {
                        "units": {"shares": [{"end": "2026-12-01", "filed": "2026-12-10", "val": 9_999_999}]}
                    }
                },
            }
        }
        self.assertEqual(extract_edgar_shares_outstanding(dei_payload), 1_600_000.0)

        gaap_only = {
            "facts": {
                "us-gaap": {
                    "CommonStockSharesOutstanding": {
                        "units": {"shares": [{"end": "2026-09-30", "filed": "2026-11-01", "val": 2_250_000}]}
                    }
                }
            }
        }
        self.assertEqual(extract_edgar_shares_outstanding(gaap_only), 2_250_000.0)
        self.assertIsNone(extract_edgar_shares_outstanding({"facts": {}}))

    def test_lookup_float_order_yfinance_then_massive_then_edgar(self) -> None:
        edgar_called = False

        def fake_http_get(url: str, headers=None, timeout=None):
            nonlocal edgar_called
            edgar_called = True
            self.assertIn("User-Agent", headers)
            return _FakeResponse(
                200,
                {
                    "facts": {
                        "dei": {
                            "EntityCommonStockSharesOutstanding": {
                                "units": {"shares": [{"end": "2026-09-30", "filed": "2026-11-10", "val": 3_456_789}]}
                            }
                        }
                    }
                },
            )

        # 1. yfinance succeeds -> Massive and EDGAR skipped
        def fake_yf_hit(sym: str):
            return SimpleNamespace(info={"floatShares": 1_234_567})

        val, prov = lookup_float_with_source(
            "abcd",
            yfinance_delay_sec=0.0,
            massive_float_map={"ABCD": 5_000_000.0},
            edgar_cik_map={"ABCD": "0000123456"},
            http_get=fake_http_get,
            yf_ticker_factory=fake_yf_hit,
        )
        self.assertEqual((val, prov), (1_234_567.0, "yfinance"))
        self.assertFalse(edgar_called)

        # 2. yfinance returns None -> Massive batch map used before EDGAR
        def fake_yf_miss(sym: str):
            return SimpleNamespace(info={})

        val_m, prov_m = lookup_float_with_source(
            "abcd",
            yfinance_delay_sec=0.0,
            massive_float_map={"ABCD": 5_000_000.0},
            edgar_cik_map={"ABCD": "0000123456"},
            http_get=fake_http_get,
            yf_ticker_factory=fake_yf_miss,
        )
        self.assertEqual((val_m, prov_m), (5_000_000.0, "massive"))
        self.assertFalse(edgar_called)

        # 3. yfinance and Massive miss -> EDGAR fallback used
        val2, prov2 = lookup_float_with_source(
            "abcd",
            yfinance_delay_sec=0.0,
            massive_float_map={},
            edgar_cik_map={"ABCD": "0000123456"},
            http_get=fake_http_get,
            yf_ticker_factory=fake_yf_miss,
        )
        self.assertEqual((val2, prov2), (3_456_789.0, "edgar"))
        self.assertTrue(edgar_called)

        # 4. All miss -> (None, "unknown")
        val3, prov3 = lookup_float_with_source(
            "nope",
            yfinance_delay_sec=0.0,
            massive_float_map={},
            edgar_cik_map={"ABCD": "0000123456"},
            http_get=fake_http_get,
            yf_ticker_factory=fake_yf_miss,
        )
        self.assertEqual((val3, prov3), (None, "unknown"))

    def test_save_empty_csv_writes_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "2026-12-15.csv"
            save_premarket_scan_csv([], out)
            df = pd.read_csv(out)
            self.assertEqual(list(df.columns), PREMARKET_SCAN_COLUMNS)
            self.assertTrue(df.empty)

    def test_google_sheets_upsert_deduplicates_and_sorts(self) -> None:
        existing = [
            {
                "trade_date": "2026-12-14",
                "symbol": "OLD",
                "prev_close": 1.0,
                "premarket_high": 1.5,
                "premarket_gain_pct": 50.0,
                "premarket_volume": 80_000,
                "float_shares": 500_000,
                "float_tier": "nano_<1M",
                "source": "alpaca_sip",
            },
            {
                "trade_date": "2026-12-15",
                "symbol": "ABCD",
                "prev_close": 2.0,
                "premarket_high": 2.5,
                "premarket_gain_pct": 25.0,
                "premarket_volume": 60_000,
                "float_shares": "",
                "float_tier": "unknown",
                "source": "alpaca_sip",
            },
        ]
        new_rows = [
            PremarketScanRow(
                trade_date="2026-12-15",
                symbol="ABCD",
                prev_close=2.0,
                premarket_high=2.8,
                premarket_gain_pct=40.0,
                premarket_volume=120_000,
                float_shares=900_000.0,
                float_tier=FloatTier.NANO,
            ),
            PremarketScanRow(
                trade_date="2026-12-15",
                symbol="WXYZ",
                prev_close=1.0,
                premarket_high=1.6,
                premarket_gain_pct=60.0,
                premarket_volume=90_000,
                float_shares=None,
                float_tier=FloatTier.UNKNOWN,
            ),
        ]
        matrix = merge_sheet_rows(existing, new_rows)
        self.assertEqual(matrix[0], PREMARKET_SCAN_COLUMNS)
        # 3 unique (date, symbol) rows: WXYZ (12-15, 60%), ABCD updated (12-15, 40%), OLD (12-14, 50%)
        self.assertEqual(len(matrix), 4)
        self.assertEqual([(r[0], r[1], r[4]) for r in matrix[1:]], [
            ("2026-12-15", "WXYZ", 60.0),
            ("2026-12-15", "ABCD", 40.0),
            ("2026-12-14", "OLD", 50.0),
        ])

        existing_values = [
            PREMARKET_SCAN_COLUMNS,
            ["2026-12-14", "OLD", 1.0, 1.5, 50.0, 80_000, 500_000, "nano_<1M", "alpaca_sip"],
            ["2026-12-15", "ABCD", 2.0, 2.5, 25.0, 60_000, "", "unknown", "alpaca_sip"],
        ]
        # Verify append-only selection skips existing (trade_date, symbol) and intra-batch duplicates
        to_append, existing_count = select_rows_to_append(
            existing_values,
            [
                *new_rows,
                PremarketScanRow(
                    trade_date="2026-12-15",
                    symbol="WXYZ",
                    prev_close=1.0,
                    premarket_high=1.7,
                    premarket_gain_pct=70.0,
                    premarket_volume=95_000,
                    float_shares=None,
                    float_tier=FloatTier.UNKNOWN,
                ),
            ],
        )
        self.assertEqual(existing_count, 2)
        self.assertEqual(len(to_append), 1)
        self.assertEqual((to_append[0][0], to_append[0][1], to_append[0][4]), ("2026-12-15", "WXYZ", 60.0))

        ws = _FakeWorksheet(existing_values)
        client = GoogleSheetsClient("sheet-123", "{}", spreadsheet_obj=_FakeSpreadsheet(ws))
        total = client.upsert_scan_rows(new_rows, tab_name="premarket_scans")
        self.assertEqual(total, 3)
        self.assertFalse(ws.cleared)
        self.assertIsNone(ws.updated_values)
        self.assertEqual(len(ws.appended_batches), 1)
        self.assertEqual(ws.appended_batches[0], to_append)
        self.assertEqual(ws.appended_option, "USER_ENTERED")
        self.assertEqual(ws.appended_table_range, "A1")

        # Empty worksheet gets header row + unique data rows in a single append_rows call
        empty_ws = _FakeWorksheet([])
        empty_client = GoogleSheetsClient("sheet-123", "{}", spreadsheet_obj=_FakeSpreadsheet(empty_ws))
        empty_total = empty_client.upsert_scan_rows(new_rows, tab_name="premarket_scans")
        self.assertEqual(empty_total, 2)
        self.assertFalse(empty_ws.cleared)
        self.assertEqual(empty_ws.appended_batches[0][0], PREMARKET_SCAN_COLUMNS)
        self.assertEqual(len(empty_ws.appended_batches[0]), 3)

        # Empty input list never clears or appends
        noop_ws = _FakeWorksheet(existing_values)
        noop_client = GoogleSheetsClient("sheet-123", "{}", spreadsheet_obj=_FakeSpreadsheet(noop_ws))
        self.assertEqual(noop_client.upsert_scan_rows([], tab_name="premarket_scans"), 0)
        self.assertFalse(noop_ws.cleared)
        self.assertEqual(noop_ws.appended_batches, [])

    def test_get_or_create_worksheet_only_catches_worksheet_not_found(self) -> None:
        import gspread

        ws = _FakeWorksheet([PREMARKET_SCAN_COLUMNS])
        missing_ss = _FakeSpreadsheet(ws, worksheet_error=gspread.WorksheetNotFound("premarket_scans"))
        client = GoogleSheetsClient("sheet-123", "{}", spreadsheet_obj=missing_ss)
        self.assertIs(client._get_or_create_worksheet(missing_ss, "premarket_scans"), ws)
        self.assertTrue(missing_ss.added_worksheet)

        err_ss = _FakeSpreadsheet(ws, worksheet_error=RuntimeError("429 rate limit"))
        with self.assertRaisesRegex(RuntimeError, "429 rate limit"):
            client._get_or_create_worksheet(err_ss, "premarket_scans")
        self.assertFalse(err_ss.added_worksheet)

    def test_cli_scan_premarket_skips_sheets_when_no_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "empty.csv"
            with (
                mock.patch("orderflow.cli.PremarketScanner.scan", return_value=[]),
                mock.patch("orderflow.cli.GoogleSheetsClient.from_secrets") as mock_sheets,
            ):
                rc = cli_main(["scan-premarket", "--date", "2027-01-01", "--out", str(out), "--write-sheet"])
            self.assertEqual(rc, 0)
            mock_sheets.assert_not_called()

    def test_fetch_daily_bars_caps_end_before_target_date(self) -> None:
        root = Path(__file__).resolve().parents[1]
        cfg = load_config(project_root=root).model_copy(update={"secrets": SecretsConfig()})
        scanner = PremarketScanner(cfg)
        captured_reqs = []

        class _FakeDataClient:
            def get_stock_bars(self, req):
                captured_reqs.append(req)
                return SimpleNamespace(df=pd.DataFrame())

        scanner.fetch_daily_bars(_FakeDataClient(), ["ABCD"], "2026-12-30", "2026-12-30")
        self.assertEqual(len(captured_reqs), 1)
        # Must end strictly before 2026-12-30 ET (prevents Alpaca recent-SIP 403 error)
        end_ts = pd.Timestamp(captured_reqs[0].end)
        if end_ts.tzinfo is None:
            end_ts = end_ts.tz_localize("UTC")
        end_et = end_ts.tz_convert("America/New_York")
        self.assertLessEqual(end_et.strftime("%Y-%m-%d"), "2026-12-29")


if __name__ == "__main__":
    unittest.main()
