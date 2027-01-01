from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import duckdb

from scripts.local_ingestion import (
    ACCOUNT_FOLDERS_ENV,
    DATABASE_PATH_ENV,
    DEFAULT_ACCOUNT_FOLDERS_PATH,
    LocalDatabase,
    LocalIngestionPipeline,
    LocalSettings,
    account_folders_path,
    add_account_folder,
    ensure_account_folders,
    load_account_folders,
)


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
        account_dir = self.settings.accounts_dir / account
        account_dir.mkdir(parents=True, exist_ok=True)
        return account_dir / name

    def test_database_sync_config_keeps_database_local_and_sets_remote_copy(self):
        shared_dir = self.data_dir.parent / "shared-database"
        shared_dir.mkdir(parents=True)
        shared_database = shared_dir / "finance.duckdb"
        sync_config = self.data_dir / "database-sync.json"
        sync_config.write_text(
            json.dumps({"remote_path": str(shared_database)}),
            encoding="utf-8",
        )

        settings = LocalSettings(data_dir=self.data_dir)

        self.assertEqual(self.data_dir / "finance.duckdb", settings.database_path)
        self.assertEqual(shared_database.resolve(), settings.remote_database_path)

    def test_valid_file_populates_database_and_stays_in_accounts(self):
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
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM inbox_file_sources").fetchone()[0])
            self.assertEqual(
                1,
                connection.execute(
                    "SELECT COUNT(*) FROM ingestion_files WHERE status = 'removed'"
                ).fetchone()[0],
            )

    def test_another_computers_missing_statement_does_not_remove_transactions(self):
        statement = self.account_file("statement.csv")
        statement.write_text(VALID_CSV, encoding="utf-8")
        shared_database = self.settings.database_path
        with patch.dict(os.environ, {DATABASE_PATH_ENV: str(shared_database)}):
            self.pipeline.run_once()
            other_settings = LocalSettings(data_dir=self.data_dir.parent / "other-computer")
            other_pipeline = LocalIngestionPipeline(other_settings)
            other_pipeline.run_once()

        with duckdb.connect(str(shared_database), read_only=True) as connection:
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM inbox_file_sources").fetchone()[0])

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
                    "SELECT status FROM inbox_file_sources WHERE file_name = 'everyday/copy.csv'"
                ).fetchone()[0],
            )
            source_uri = connection.execute(
                "SELECT DISTINCT source_file_uri FROM transactions"
            ).fetchone()[0]
            self.assertTrue(source_uri.endswith("/copy.csv"))

    def test_cross_device_duplicate_takes_ownership_when_original_is_deleted(self):
        root = Path(self.temp_dir.name)
        shared_database = root / "shared.duckdb"
        settings_a = LocalSettings(data_dir=root / "device-a")
        settings_b = LocalSettings(data_dir=root / "device-b")
        file_a = settings_a.accounts_dir / "everyday" / "statement.csv"
        file_b = settings_b.accounts_dir / "everyday" / "copy.csv"
        for path in (file_a, file_b):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(VALID_CSV, encoding="utf-8")

        with patch.dict(os.environ, {DATABASE_PATH_ENV: str(shared_database)}):
            pipeline_a = LocalIngestionPipeline(settings_a)
            self.assertEqual(1, pipeline_a.run_once()["processed"])
            pipeline_b = LocalIngestionPipeline(settings_b)
            self.assertEqual(1, pipeline_b.run_once()["duplicate"])
            self.assertNotEqual(settings_a.device_id, settings_b.device_id)

            file_a.unlink()
            self.assertEqual(1, pipeline_a.run_once()["removed"])

            with duckdb.connect(str(shared_database), read_only=True) as connection:
                owners = connection.execute(
                    "SELECT device_id, source_path, status FROM inbox_file_sources"
                ).fetchall()
                uris = connection.execute(
                    "SELECT DISTINCT source_file_uri FROM transactions"
                ).fetchall()
                self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            self.assertEqual(
                [(settings_b.device_id, str(file_b.resolve()), "processed")],
                owners,
            )
            self.assertEqual([(file_b.resolve().as_uri(),)], uris)

            file_b.unlink()
            self.assertEqual(1, pipeline_b.run_once()["removed"])
            with duckdb.connect(str(shared_database), read_only=True) as connection:
                self.assertEqual(
                    0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
                )
                self.assertEqual(
                    0,
                    connection.execute("SELECT COUNT(*) FROM inbox_file_sources").fetchone()[0],
                )

    def test_offline_startup_does_not_create_empty_database_before_remote_returns(self):
        root = Path(self.temp_dir.name)
        remote_dir = root / "not-mounted-yet"
        remote_database = remote_dir / "finance.duckdb"
        offline_dir = root / "offline-device"
        offline_dir.mkdir()
        (offline_dir / "database-sync.json").write_text(
            json.dumps({"remote_path": str(remote_database)}), encoding="utf-8"
        )
        offline_settings = LocalSettings(data_dir=offline_dir)

        pipeline = LocalIngestionPipeline(offline_settings)
        self.assertFalse(offline_settings.database_path.exists())
        self.assertEqual(0, pipeline.run_once()["processed"])
        self.assertFalse(offline_settings.database_path.exists())

        staging_settings = LocalSettings(data_dir=root / "staging-device")
        LocalDatabase(staging_settings).bootstrap()
        with duckdb.connect(str(staging_settings.database_path)) as connection:
            connection.execute("CHECKPOINT")
        remote_dir.mkdir()
        remote_database.write_bytes(staging_settings.database_path.read_bytes())

        pipeline.run_once()
        self.assertIn(
            pipeline.database_sync_result.action,
            {"remote_to_local", "local_to_remote", "in_sync"},
        )
        self.assertTrue(offline_settings.database_path.exists())
        with duckdb.connect(str(offline_settings.database_path), read_only=True) as connection:
            self.assertEqual(
                0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            )

    def test_unsupported_file_stays_in_accounts_for_review(self):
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

    def test_file_at_accounts_root_requires_account_folder(self):
        statement = self.settings.accounts_dir / "statement.csv"
        statement.write_text(VALID_CSV, encoding="utf-8")

        result = self.pipeline.run_once()

        self.assertEqual(1, result["needs_review"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
            error_code = connection.execute(
                "SELECT error_code FROM inbox_file_sources WHERE source_path = ?",
                [str(statement.resolve())],
            ).fetchone()[0]
            self.assertEqual("missing_account_folder", error_code)

    def test_legacy_inbox_folder_is_renamed_to_accounts(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "finance"
            legacy_statement = data_dir / "Inbox" / "everyday" / "statement.csv"
            legacy_statement.parent.mkdir(parents=True)
            legacy_statement.write_text(VALID_CSV, encoding="utf-8")

            pipeline = LocalIngestionPipeline(LocalSettings(data_dir=data_dir))
            result = pipeline.run_once()

            self.assertFalse((data_dir / "Inbox").exists())
            self.assertTrue((data_dir / "accounts" / "everyday" / "statement.csv").exists())
            self.assertEqual(1, result["processed"])

    def test_legacy_inbox_folder_merges_into_existing_accounts(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "finance"
            existing = data_dir / "accounts" / "everyday" / "existing.csv"
            existing.parent.mkdir(parents=True)
            existing.write_text(
                "Date,Description,Amount,Currency\n01/08/2026,Coffee,-5.50,AUD\n",
                encoding="utf-8",
            )
            legacy_statement = data_dir / "Inbox" / "savings" / "legacy.csv"
            legacy_statement.parent.mkdir(parents=True)
            legacy_statement.write_text(VALID_CSV, encoding="utf-8")

            pipeline = LocalIngestionPipeline(LocalSettings(data_dir=data_dir))
            result = pipeline.run_once()

            self.assertFalse((data_dir / "Inbox").exists())
            self.assertTrue(existing.exists())
            self.assertTrue((data_dir / "accounts" / "savings" / "legacy.csv").exists())
            self.assertEqual(2, result["processed"])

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
            file_name = connection.execute("SELECT file_name FROM inbox_file_sources").fetchone()[0]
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

    def write_manual_entry(self, name: str, **overrides) -> Path:
        payload = {
            "version": 1,
            "transaction_id": "8a1f5c1e-2a64-4f5e-9f7e-1b2c3d4e5f60",
            "household_id": "home",
            "account_id": "everyday",
            "transaction_date": "2026-08-05",
            "description": "Woolworths",
            "counterparty": None,
            "category_input": None,
            "transaction_type": "expense",
            "amount": "12.50",
            "currency": "AUD",
        }
        payload.update(overrides)
        path = self.settings.manual_entries_dir / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_manual_entry_is_imported_categorized_and_removed(self):
        entry_path = self.write_manual_entry("entry.json")

        result = self.pipeline.run_once()

        self.assertEqual(1, result["manual_added"])
        self.assertEqual(0, result["manual_invalid"])
        self.assertFalse(entry_path.exists())
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            row = connection.execute(
                """
                SELECT transaction_id, household_id, account_id, transaction_date,
                       description, category_input, transaction_type, amount, currency,
                       status, source_system, source_record_id, source_file_uri,
                       category_id, signed_amount
                FROM v_transactions
                """
            ).fetchone()
            payload = json.loads(
                connection.execute("SELECT source_payload FROM transactions").fetchone()[0]
            )
        self.assertEqual("8a1f5c1e-2a64-4f5e-9f7e-1b2c3d4e5f60", row[0])
        self.assertEqual("home", row[1])
        self.assertEqual("everyday", row[2])
        self.assertEqual("2026-08-05", row[3].isoformat())
        self.assertEqual("Woolworths", row[4])
        self.assertIsNone(row[5])
        self.assertEqual("expense", row[6])
        self.assertEqual(12.5, float(row[7]))
        self.assertEqual("AUD", row[8])
        self.assertEqual("posted", row[9])
        self.assertEqual("mobile_manual", row[10])
        self.assertEqual(row[0], row[11])
        self.assertIsNone(row[12])
        self.assertEqual("groceries", row[13])
        self.assertEqual(-12.5, float(row[14]))
        self.assertEqual("mobile_manual", payload["origin"])

        self.assertEqual(0, self.pipeline.run_once()["manual_added"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])

    def test_manual_entry_income_and_explicit_category(self):
        self.write_manual_entry(
            "income.json",
            transaction_id="11111111-1111-4111-8111-111111111111",
            transaction_type="income",
            description="Monthly salary",
            counterparty="Acme Pty Ltd",
            amount=2500,
        )
        self.write_manual_entry(
            "categorized.json",
            transaction_id="22222222-2222-4222-8222-222222222222",
            description="Woolworths",
            category_input="dining",
            amount="9.995",
        )

        result = self.pipeline.run_once()

        self.assertEqual(2, result["manual_added"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            rows = {
                row[0]: row[1:]
                for row in connection.execute(
                    """
                    SELECT description, transaction_type, category_input, category_id,
                           signed_amount, counterparty
                    FROM v_transactions
                    """
                ).fetchall()
            }
        self.assertEqual(("income", None, "salary", 2500.0, "Acme Pty Ltd"), tuple(rows["Monthly salary"]))
        self.assertEqual(("expense", "dining", "dining", -10.0, None), tuple(rows["Woolworths"]))

    def test_manual_entry_upsert_replaces_existing_transaction(self):
        self.write_manual_entry("first.json")
        self.pipeline.run_once()
        self.write_manual_entry("second.json", description="Aldi", amount="30.00", category_input=None)

        result = self.pipeline.run_once()

        self.assertEqual(1, result["manual_added"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            rows = connection.execute(
                "SELECT description, amount, category_id FROM v_transactions"
            ).fetchall()
        self.assertEqual([("Aldi", 30.0, "groceries")], [(r[0], float(r[1]), r[2]) for r in rows])
        self.assertFalse((self.settings.manual_entries_dir / "first.json").exists())
        self.assertFalse((self.settings.manual_entries_dir / "second.json").exists())

    def test_invalid_manual_entries_are_quarantined(self):
        invalid_payloads = {
            "bad_json.json": "{not json",
            "wrong_household.json": json.dumps(
                {"transaction_id": "33333333-3333-4333-8333-333333333333", "household_id": "other"}
            ),
            "bad_account.json": json.dumps(
                {
                    "transaction_id": "44444444-4444-4444-8444-444444444444",
                    "household_id": "home",
                    "account_id": "Amex Platinum",
                    "transaction_date": "2026-08-05",
                    "description": "Coffee",
                    "transaction_type": "expense",
                    "amount": "5.00",
                    "currency": "AUD",
                }
            ),
            "tiny_amount.json": json.dumps(
                {
                    "transaction_id": "55555555-5555-4555-8555-555555555555",
                    "household_id": "home",
                    "account_id": "everyday",
                    "transaction_date": "2026-08-05",
                    "description": "Coffee",
                    "transaction_type": "expense",
                    "amount": "0.001",
                    "currency": "AUD",
                }
            ),
        }
        for name, content in invalid_payloads.items():
            (self.settings.manual_entries_dir / name).write_text(content, encoding="utf-8")

        result = self.pipeline.run_once()

        self.assertEqual(len(invalid_payloads), result["manual_invalid"])
        self.assertEqual(0, result["manual_added"])
        self.assertEqual(0, result["errors"])
        for name in invalid_payloads:
            self.assertFalse((self.settings.manual_entries_dir / name).exists())
            self.assertTrue((self.settings.manual_entries_dir / f"{name}.invalid").exists())
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])

        (self.settings.manual_entries_dir / "bad_json.json").write_text("still bad", encoding="utf-8")
        self.pipeline.run_once()
        self.assertTrue((self.settings.manual_entries_dir / "bad_json.json.1.invalid").exists())

    def test_local_data_and_tmp_files_are_ignored_by_manual_drain(self):
        (self.settings.manual_entries_dir / ".entry.json.tmp").write_text("{}", encoding="utf-8")
        (self.settings.manual_entries_dir / "notes.txt").write_text("hello", encoding="utf-8")

        result = self.pipeline.run_once()

        self.assertEqual(0, result["manual_added"])
        self.assertEqual(0, result["manual_invalid"])
        self.assertTrue((self.settings.manual_entries_dir / ".entry.json.tmp").exists())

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

    def test_manual_category_override_survives_recategorization_and_removal(self):
        statement = self.account_file("statement.csv")
        statement.write_text(
            "Date,Description,Amount,Category\n"
            "01/08/2026,Woolworths,-5.50,\n"
            "02/08/2026,Corner Store,-3.00,my_custom_category\n",
            encoding="utf-8",
        )
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            ids = dict(
                connection.execute(
                    "SELECT description, transaction_id FROM v_transactions"
                ).fetchall()
            )
        database = LocalDatabase(self.settings)
        self.assertEqual(
            2,
            database.set_category_overrides(
                [(ids["Woolworths"], "dining"), (ids["Corner Store"], "shopping")]
            ),
        )
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
        self.assertEqual(
            {"Woolworths": "dining", "Corner Store": "shopping"}, categories
        )

        with self.assertRaises(ValueError):
            database.set_category_overrides(
                [(ids["Woolworths"], "travel"), ("missing-id", "travel")]
            )
        with self.assertRaises(ValueError):
            database.set_category_overrides([(ids["Woolworths"], "Not Valid")])

        self.settings.category_rules_path.write_text(
            '{"rules":[{"name":"override-test","category_id":"housing",'
            '"keywords":["woolworths","corner store"]}]}',
            encoding="utf-8",
        )
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
            override_rows = connection.execute(
                "SELECT category_id FROM transaction_category_overrides"
            ).fetchall()
        self.assertEqual(
            {"Woolworths": "dining", "Corner Store": "shopping"}, categories
        )
        self.assertEqual(
            {"dining", "shopping"}, {row[0] for row in override_rows}
        )

        statement.unlink()
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(
                0,
                connection.execute(
                    "SELECT COUNT(*) FROM transaction_category_overrides"
                ).fetchone()[0],
            )

    def test_manual_category_override_updates_all_transactions_for_vendor(self):
        statement = self.account_file("statement.csv")
        statement.write_text(
            "Date,Description,Counterparty,Amount\n"
            "01/08/2026,Card payment,Woolworths,-5.50\n"
            "02/08/2026,Online order,woolworths,-6.20\n"
            "03/08/2026,Corner Store,,-3.00\n"
            "04/08/2026,corner store,,-4.00\n"
            "05/08/2026,Other vendor,Other vendor,-2.50\n",
            encoding="utf-8",
        )
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            ids = dict(
                connection.execute(
                    "SELECT description, transaction_id FROM v_transactions"
                ).fetchall()
            )

        database = LocalDatabase(self.settings)
        self.assertEqual(
            2, database.set_category_overrides([(ids["Card payment"], "dining")])
        )
        self.assertEqual(
            2, database.set_category_overrides([(ids["Corner Store"], "shopping")])
        )
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
        self.assertEqual(
            {
                "Card payment": "dining",
                "Online order": "dining",
                "Corner Store": "shopping",
                "corner store": "shopping",
                "Other vendor": "uncategorized",
            },
            categories,
        )

        with self.assertRaisesRegex(ValueError, "same vendor"):
            database.set_category_overrides(
                [
                    (ids["Card payment"], "travel"),
                    (ids["Online order"], "groceries"),
                ]
            )
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories_after_conflict = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
        self.assertEqual(categories, categories_after_conflict)

    def test_vendor_category_mapping_applies_to_future_transactions(self):
        statement = self.account_file("statement.csv")
        statement.write_text(
            "Date,Description,Counterparty,Amount\n"
            "01/08/2026,Card payment,Woolworths,-5.50\n",
            encoding="utf-8",
        )
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            transaction_id = connection.execute(
                "SELECT transaction_id FROM v_transactions"
            ).fetchone()[0]

        database = LocalDatabase(self.settings)
        self.assertEqual(1, database.set_category_overrides([(transaction_id, "dining")]))
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(
                [("woolworths", "dining")],
                connection.execute(
                    "SELECT vendor_key, category_id FROM vendor_category_overrides"
                ).fetchall(),
            )

        future_statement = self.account_file("future.csv")
        future_statement.write_text(
            "Date,Description,Counterparty,Category,Amount\n"
            "02/08/2026,Online order,woolworths,groceries,-6.20\n",
            encoding="utf-8",
        )
        self.write_manual_entry(
            "future-manual.json",
            transaction_id="33333333-3333-4333-8333-333333333333",
            description="Weekly shop",
            counterparty="Woolworths",
            category_input="groceries",
        )
        self.pipeline.run_once()

        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
        self.assertEqual(
            {
                "Card payment": "dining",
                "Online order": "dining",
                "Weekly shop": "dining",
            },
            categories,
        )

        future_statement.unlink()
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(
                [("woolworths", "dining")],
                connection.execute(
                    "SELECT vendor_key, category_id FROM vendor_category_overrides"
                ).fetchall(),
            )


class AccountFolderSkeletonTests(unittest.TestCase):
    def test_default_skeleton_is_valid(self):
        folders = load_account_folders(DEFAULT_ACCOUNT_FOLDERS_PATH)

        self.assertGreater(len(folders), 0)
        self.assertEqual(len(folders), len({name.casefold() for name in folders}))

    def test_account_folders_path_honours_environment_override(self):
        with tempfile.TemporaryDirectory() as temp:
            custom = Path(temp) / "custom.json"
            previous = os.environ.get(ACCOUNT_FOLDERS_ENV)
            os.environ[ACCOUNT_FOLDERS_ENV] = str(custom)
            try:
                self.assertEqual(custom.resolve(), account_folders_path())
            finally:
                if previous is None:
                    os.environ.pop(ACCOUNT_FOLDERS_ENV, None)
                else:
                    os.environ[ACCOUNT_FOLDERS_ENV] = previous

    def test_add_account_folder_updates_skeleton_and_creates_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skeleton = root / "account_folders.json"
            skeleton.write_text('{"folders": ["up", "amex_credit_card"]}\n', encoding="utf-8")
            accounts_dir = root / "local_data" / "accounts"
            existing = accounts_dir / "amex_credit_card" / "keep.pdf"
            existing.parent.mkdir(parents=True)
            existing.write_text("keep", encoding="utf-8")

            folder, added = add_account_folder(
                "Everyday Savings",
                accounts_dir=accounts_dir,
                skeleton_path=skeleton,
            )

            self.assertEqual("everyday_savings", folder)
            self.assertTrue(added)
            self.assertTrue((accounts_dir / "everyday_savings").is_dir())
            self.assertEqual("keep", existing.read_text(encoding="utf-8"))
            payload = json.loads(skeleton.read_text(encoding="utf-8"))
            self.assertEqual(
                ["amex_credit_card", "everyday_savings", "up"],
                payload["folders"],
            )

            folder_again, added_again = add_account_folder(
                "Everyday  Savings",
                accounts_dir=accounts_dir,
                skeleton_path=skeleton,
            )

            self.assertEqual("everyday_savings", folder_again)
            self.assertFalse(added_again)
            self.assertEqual(
                payload,
                json.loads(skeleton.read_text(encoding="utf-8")),
            )

            with self.assertRaises(ValueError):
                add_account_folder("!!!", accounts_dir=accounts_dir, skeleton_path=skeleton)

    def test_local_settings_creates_skeleton_folders_and_keeps_existing_files(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "finance"
            existing = data_dir / "accounts" / "up" / "statement.csv"
            existing.parent.mkdir(parents=True)
            existing.write_text("keep me", encoding="utf-8")
            extra = data_dir / "accounts" / "manual_account"
            extra.mkdir()

            LocalSettings(
                data_dir=data_dir,
                account_folders=("amex_credit_card", "up"),
            ).ensure_directories()

            self.assertTrue((data_dir / "accounts" / "amex_credit_card").is_dir())
            self.assertEqual("keep me", existing.read_text(encoding="utf-8"))
            self.assertTrue(extra.is_dir())

    def test_load_account_folders_rejects_invalid_skeletons(self):
        invalid = (
            '{"folders": ["../escape"]}',
            '{"folders": [".hidden"]}',
            '{"folders": ["amex", "AMEX"]}',
            '{"folders": [""]}',
            '{"folders": [42]}',
            '{"folders": "amex"}',
            "[]",
            "not json",
        )
        with tempfile.TemporaryDirectory() as temp:
            for index, content in enumerate(invalid):
                path = Path(temp) / f"skeleton-{index}.json"
                path.write_text(content, encoding="utf-8")
                with self.subTest(content=content):
                    with self.assertRaises(ValueError):
                        load_account_folders(path)
            with self.assertRaises(ValueError):
                load_account_folders(Path(temp) / "missing.json")

    def test_ensure_account_folders_rejects_existing_file_with_folder_name(self):
        with tempfile.TemporaryDirectory() as temp:
            accounts_dir = Path(temp) / "accounts"
            accounts_dir.mkdir()
            (accounts_dir / "up").write_text("not a folder", encoding="utf-8")

            with self.assertRaises(ValueError):
                ensure_account_folders(accounts_dir, ("up",))


if __name__ == "__main__":
    unittest.main()
