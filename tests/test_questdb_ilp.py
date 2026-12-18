from __future__ import annotations

import math
import unittest

from orderflow.storage.questdb_loader import _build_ilp_line


class TestQuestDBIlpFormatting(unittest.TestCase):
    def test_nan_and_inf_floats_are_omitted_from_ilp_line(self) -> None:
        line = _build_ilp_line(
            table="tbbo_ticks",
            tags={"symbol": "NWGL", "trade_date": "2026-12-15"},
            int_fields={"size": 100, "ts_event_ns": 1765800000000000000},
            float_fields={"price": 5.25, "bid_px": math.nan, "ask_px": math.inf},
            ts_ns=1765800000000000000,
        )
        self.assertIn("price=5.25", line)
        self.assertNotIn("bid_px=", line)
        self.assertNotIn("ask_px=", line)
        self.assertNotIn("nan", line.lower())


if __name__ == "__main__":
    unittest.main()
