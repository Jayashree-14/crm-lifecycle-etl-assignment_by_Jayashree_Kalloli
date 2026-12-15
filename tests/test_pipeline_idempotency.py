"""Integration tests for full pipeline execution, idempotency, and snapshot history."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from src.pipeline import run_pipeline

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
CONFIG_PATH = PROJECT_ROOT / "config" / "rules.json"


class TestPipelineIdempotency(unittest.TestCase):
    def test_rerun_same_date_is_idempotent_and_preserves_other_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "output"
            res1 = run_pipeline(RAW_DIR, out_dir, CONFIG_PATH, date(2026, 11, 16))
            res2 = run_pipeline(RAW_DIR, out_dir, CONFIG_PATH, date(2026, 11, 16))

            self.assertEqual(res1["clean_leads"], 240)
            self.assertEqual(res2["clean_leads"], 240)
            self.assertEqual(res1["queue_counts"], res2["queue_counts"])

            conn = sqlite3.connect(out_dir / "warehouse.db")
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM dim_leads").fetchone()[0], 240)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM lead_routing").fetchone()[0], 240)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fact_activities").fetchone()[0], 942)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fact_opportunities").fetchone()[0], 99)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fact_orders").fetchone()[0], 66)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fact_tickets").fetchone()[0], 81)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM lead_lifecycle_snapshots").fetchone()[0], 240
                )
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM etl_runs").fetchone()[0], 2)

                # Running for next day adds a second snapshot without duplicating current-state tables.
                run_pipeline(RAW_DIR, out_dir, CONFIG_PATH, date(2026, 11, 17))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM dim_leads").fetchone()[0], 240)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM lead_lifecycle_snapshots").fetchone()[0], 480
                )
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
