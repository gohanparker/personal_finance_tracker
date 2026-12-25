from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.local_ingestion import LocalIngestionPipeline, LocalSettings
from scripts.sheets_export import read_export_tables


class SheetsExportTests(unittest.TestCase):
    def test_reporting_tables_are_sheet_ready(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = LocalSettings(data_dir=Path(temp_dir) / "finance")
            pipeline = LocalIngestionPipeline(settings)
            account_dir = settings.accounts_dir / "everyday"
            account_dir.mkdir(parents=True, exist_ok=True)
            (account_dir / "statement.csv").write_text(
                "Date,Description,Amount,Currency\n"
                "01/08/2026,Coffee,-5.50,AUD\n"
                "02/08/2026,Salary,2500.00,AUD\n",
                encoding="utf-8",
            )
            pipeline.run_once()

            tables = read_export_tables(settings.database_path)

            self.assertEqual(
                [
                    "transactions",
                    "monthly_cashflow",
                    "category_spend",
                    "ingestion_status",
                    "sync_metadata",
                ],
                list(tables),
            )
            self.assertEqual(3, len(tables["transactions"]))
            self.assertEqual(2, len(tables["monthly_cashflow"]))
            self.assertEqual("transaction_date", tables["transactions"][0][0])
            self.assertIsInstance(tables["transactions"][1][6], float)


if __name__ == "__main__":
    unittest.main()
