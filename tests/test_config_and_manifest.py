from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orderflow.config import SecretsConfig, load_config
from orderflow.data.manifest import DownloadManifest


class TestConfigAndManifest(unittest.TestCase):
    def test_secrets_are_masked_and_loaded_from_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "DATABENTO_API_KEY=db-secret123456\nALPACA_API_KEY=PKTEST9999\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                secrets = SecretsConfig.from_env(env_path)
            summary = secrets.masked_summary()
            self.assertNotIn("secret123456", str(summary))
            self.assertEqual(summary["databento_api_key"], "db-...456")
            self.assertEqual(secrets.databento_api_key.get_secret_value(), "db-secret123456")

    def test_load_project_config(self) -> None:
        root = Path(__file__).resolve().parents[1]
        cfg = load_config(project_root=root)
        self.assertEqual(cfg.databento.schema_name, "tbbo")
        self.assertEqual(cfg.databento.session_start_et, "04:00:00")
        self.assertEqual(cfg.databento.session_end_et, "20:00:00")
        self.assertIn("10s", cfg.bars.timeframes)

    def test_manifest_prevents_redownload_and_tracks_spend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = DownloadManifest(root / "manifest.sqlite")
            raw_file = root / "ABCD.dbn.zst"
            pq_file = root / "ABCD.parquet"
            raw_file.write_bytes(b"dbn")
            pq_file.write_bytes(b"pq")

            self.assertFalse(manifest.is_cached("EQUS.MINI", "tbbo", "ABCD", "2025-12-10"))
            manifest.record_download(
                dataset="EQUS.MINI",
                schema_name="tbbo",
                symbol="abcd",
                trade_date="2025-12-10",
                raw_dbn_path=raw_file,
                parquet_path=pq_file,
                estimated_cost_usd=0.42,
                billable_bytes=123456,
                row_count=5000,
            )
            self.assertTrue(manifest.is_cached("EQUS.MINI", "tbbo", "ABCD", "2025-12-10"))
            self.assertAlmostEqual(manifest.total_spent_usd(), 0.42, places=6)


if __name__ == "__main__":
    unittest.main()
