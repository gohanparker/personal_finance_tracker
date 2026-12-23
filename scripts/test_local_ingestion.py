from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import duckdb

from scripts.local_ingestion import LocalIngestionPipeline, LocalSettings


VALID_CSV = (
    "Date,Description,Amount,Currency\n"
    "01/08/2026,Coffee,-5.50,AUD\n"
    "02/08/2026,Salary,2500.00,AUD\n"
)


class LocalIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.settings = LocalSettings(data_dir=self.data_dir)
        self.pipeline = LocalIngestionPipeline(self.settings)

    def tearDown(self):
        self.temp_dir.cleanup()

    def account_file(self, name: str, account: str = "everyday") -> Path:
        account_dir = self.settings.inbox_dir / account
        account_dir.mkdir(parents=True, exist_ok=True)
        return account_dir / name

    def test_valid_file_populates_database_and_stays_in_inbox(self):
        statement = self.account_file("statement.csv")
        statement.write_text(VALID_CSV, encoding="utf-8")

        result = self.pipeline.run_once()

        self.assertEqual(1, result["processed"])
        self.assertTrue(statement.exists())
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(
                "everyday",
                connection.execute("SELECT DISTINCT account_id FROM transactions").fetchone()[0],
            )
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
            self.assertEqual("uncategorized", categories["Coffee"])
            self.assertEqual("salary", categories["Salary"])
            monthly = connection.execute(
                "SELECT income_amount, expense_amount FROM mart_monthly_cashflow"
            ).fetchone()
            self.assertEqual((2500, 5.5), tuple(float(value) for value in monthly))

    def test_unchanged_file_is_not_reprocessed(self):
        self.account_file("statement.csv").write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()

        result = self.pipeline.run_once()

        self.assertEqual(1, result["unchanged"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM ingestion_files").fetchone()[0])

    def test_same_content_is_skipped_as_duplicate(self):
        self.account_file("first.csv").write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()
        self.account_file("copy.csv").write_text(VALID_CSV, encoding="utf-8")

        result = self.pipeline.run_once()

        self.assertEqual(1, result["duplicate"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(
                1,
                connection.execute(
                    "SELECT COUNT(*) FROM ingestion_files WHERE status = 'duplicate'"
                ).fetchone()[0],
            )

    def test_deleting_file_removes_its_transactions(self):
        statement = self.account_file("statement.csv")
        statement.write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()
        statement.unlink()

        result = self.pipeline.run_once()

        self.assertEqual(1, result["removed"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM inbox_files").fetchone()[0])
            self.assertEqual(
                1,
                connection.execute(
                    "SELECT COUNT(*) FROM ingestion_files WHERE status = 'removed'"
                ).fetchone()[0],
            )

    def test_changing_file_replaces_its_transactions(self):
        statement = self.account_file("statement.csv")
        statement.write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()
        statement.write_text(
            "Date,Description,Amount,Currency\n03/08/2026,Rent,-1200.00,AUD\n",
            encoding="utf-8",
        )

        result = self.pipeline.run_once()

        self.assertEqual(1, result["processed"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(
                "Rent", connection.execute("SELECT description FROM transactions").fetchone()[0]
            )

    def test_duplicate_takes_ownership_when_original_is_deleted(self):
        first = self.account_file("first.csv")
        copy = self.account_file("copy.csv")
        first.write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()
        copy.write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()
        first.unlink()

        result = self.pipeline.run_once()

        self.assertEqual(1, result["removed"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(
                "processed",
                connection.execute(
                    "SELECT status FROM inbox_files WHERE file_name = 'everyday/copy.csv'"
                ).fetchone()[0],
            )
            source_uri = connection.execute(
                "SELECT DISTINCT source_file_uri FROM transactions"
            ).fetchone()[0]
            self.assertTrue(source_uri.endswith("/copy.csv"))

    def test_unsupported_file_stays_in_inbox_for_review(self):
        notes = self.account_file("notes.docx")
        notes.write_bytes(b"not supported")

        result = self.pipeline.run_once()

        self.assertEqual(1, result["needs_review"])
        self.assertTrue(notes.exists())
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            error_code = connection.execute(
                "SELECT error_code FROM ingestion_files WHERE status = 'needs_review'"
            ).fetchone()[0]
            self.assertEqual("unsupported_file_type", error_code)

        result = self.pipeline.run_once()
        self.assertEqual(1, result["unchanged"])

    def test_file_at_inbox_root_requires_account_folder(self):
        statement = self.settings.inbox_dir / "statement.csv"
        statement.write_text(VALID_CSV, encoding="utf-8")

        result = self.pipeline.run_once()

        self.assertEqual(1, result["needs_review"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            error_code = connection.execute(
                "SELECT error_code FROM inbox_files WHERE source_path = ?",
                [str(statement.resolve())],
            ).fetchone()[0]
            self.assertEqual("missing_account_folder", error_code)

    def test_account_folder_overrides_csv_account_column(self):
        statement = self.account_file("statement.csv", account="Amex Platinum")
        statement.write_text(
            "Date,Description,Amount,Account\n01/08/2026,Coffee,-5.50,wrong_account\n",
            encoding="utf-8",
        )

        result = self.pipeline.run_once()

        self.assertEqual(1, result["processed"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            account_id = connection.execute(
                "SELECT DISTINCT account_id FROM transactions"
            ).fetchone()[0]
            file_name = connection.execute("SELECT file_name FROM inbox_files").fetchone()[0]
            self.assertEqual("amex_platinum", account_id)
            self.assertEqual("Amex Platinum/statement.csv", file_name)

    def test_csv_category_takes_precedence_over_inferred_category(self):
        statement = self.account_file("statement.csv")
        statement.write_text(
            "Date,Description,Amount,Category\n"
            "01/08/2026,Woolworths,-5.50,my_custom_category\n",
            encoding="utf-8",
        )

        self.pipeline.run_once()

        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            category_id = connection.execute(
                "SELECT category_id FROM v_transactions"
            ).fetchone()[0]
            self.assertEqual("my_custom_category", category_id)

    def test_editing_rules_recategorizes_unchanged_transactions(self):
        statement = self.account_file("statement.csv")
        statement.write_text(
            "Date,Description,Amount\n01/08/2026,Corner Store,-5.50\n",
            encoding="utf-8",
        )
        self.pipeline.run_once()
        self.settings.category_rules_path.write_text(
            '{"rules":[{"name":"corner","category_id":"groceries",'
            '"keywords":["corner store"]}]}',
            encoding="utf-8",
        )

        result = self.pipeline.run_once()

        self.assertEqual(1, result["unchanged"])
        self.assertEqual(1, result["recategorized"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            category_id = connection.execute(
                "SELECT category_id FROM v_transactions"
            ).fetchone()[0]
            self.assertEqual("groceries", category_id)


if __name__ == "__main__":
    unittest.main()
