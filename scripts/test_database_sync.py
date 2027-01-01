from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import duckdb

from scripts.database_sync import DatabaseSyncConflict, sync_database_copies
from scripts.local_accounts import AccountStore
from scripts.local_ingestion import LocalSettings


class DatabaseSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.data_dir = root / "local_data"
        self.data_dir.mkdir()
        self.remote_path = root / "shared" / "finance.duckdb"
        self.remote_path.parent.mkdir()
        (self.data_dir / "database-sync.json").write_text(
            json.dumps({"remote_path": str(self.remote_path)}), encoding="utf-8"
        )
        self.settings = LocalSettings(data_dir=self.data_dir)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_database(self, path: Path, values: tuple[int, ...]) -> None:
        with duckdb.connect(str(path)) as connection:
            connection.execute("CREATE TABLE entries (value INTEGER)")
            connection.executemany(
                "INSERT INTO entries VALUES (?)", [(value,) for value in values]
            )

    def _append(self, path: Path, value: int) -> None:
        with duckdb.connect(str(path)) as connection:
            connection.execute("INSERT INTO entries VALUES (?)", [value])

    def _values(self, path: Path) -> list[int]:
        with duckdb.connect(str(path), read_only=True) as connection:
            return [row[0] for row in connection.execute(
                "SELECT value FROM entries ORDER BY value"
            ).fetchall()]

    def test_first_sync_downloads_remote_database_to_local_copy(self) -> None:
        self._create_database(self.remote_path, (1,))

        result = sync_database_copies(self.settings)

        self.assertEqual("remote_to_local", result.action)
        self.assertEqual([1], self._values(self.settings.database_path))
        self.assertEqual([1], self._values(self.remote_path))

    def test_local_changes_fast_forward_to_remote(self) -> None:
        self._create_database(self.remote_path, (1,))
        sync_database_copies(self.settings)
        self._append(self.settings.database_path, 2)

        result = sync_database_copies(self.settings)

        self.assertEqual("local_to_remote", result.action)
        self.assertEqual([1, 2], self._values(self.remote_path))

    def test_remote_changes_fast_forward_to_local(self) -> None:
        self._create_database(self.remote_path, (1,))
        sync_database_copies(self.settings)
        self._append(self.remote_path, 2)

        result = sync_database_copies(self.settings)

        self.assertEqual("remote_to_local", result.action)
        self.assertEqual([1, 2], self._values(self.settings.database_path))

    def test_divergent_changes_raise_conflict_and_preserve_both_copies(self) -> None:
        self._create_database(self.remote_path, (1,))
        sync_database_copies(self.settings)
        self._append(self.settings.database_path, 2)
        self._append(self.remote_path, 3)

        with self.assertRaisesRegex(
            DatabaseSyncConflict, "Both copies were preserved"
        ):
            sync_database_copies(self.settings)

        self.assertEqual([1, 2], self._values(self.settings.database_path))
        self.assertEqual([1, 3], self._values(self.remote_path))

    def _create_keyed_database(self) -> None:
        with duckdb.connect(str(self.remote_path)) as connection:
            connection.execute(
                "CREATE TABLE entries (entry_id INTEGER PRIMARY KEY, amount INTEGER, memo VARCHAR)"
            )
            connection.execute("INSERT INTO entries VALUES (1, 10, 'base')")

    def _keyed_rows(self, path: Path) -> list[tuple]:
        with duckdb.connect(str(path), read_only=True) as connection:
            return connection.execute(
                "SELECT entry_id, amount, memo FROM entries ORDER BY entry_id"
            ).fetchall()

    def test_independent_additions_from_both_computers_are_merged(self) -> None:
        self._create_keyed_database()
        sync_database_copies(self.settings)
        with duckdb.connect(str(self.settings.database_path)) as connection:
            connection.execute("INSERT INTO entries VALUES (2, 20, 'local')")
        with duckdb.connect(str(self.remote_path)) as connection:
            connection.execute("INSERT INTO entries VALUES (3, 30, 'remote')")

        result = sync_database_copies(self.settings)

        self.assertEqual("merged", result.action)
        self.assertEqual(
            [(1, 10, "base"), (2, 20, "local"), (3, 30, "remote")],
            self._keyed_rows(self.settings.database_path),
        )
        self.assertEqual(self._keyed_rows(self.settings.database_path), self._keyed_rows(self.remote_path))

    def test_independent_field_edits_on_same_transaction_are_merged(self) -> None:
        self._create_keyed_database()
        sync_database_copies(self.settings)
        with duckdb.connect(str(self.settings.database_path)) as connection:
            connection.execute("UPDATE entries SET amount = 11 WHERE entry_id = 1")
        with duckdb.connect(str(self.remote_path)) as connection:
            connection.execute("UPDATE entries SET memo = 'remote edit' WHERE entry_id = 1")

        result = sync_database_copies(self.settings)

        self.assertEqual("merged", result.action)
        self.assertEqual([(1, 11, "remote edit")], self._keyed_rows(self.remote_path))

    def test_conflicting_field_edits_are_preserved_for_review(self) -> None:
        self._create_keyed_database()
        sync_database_copies(self.settings)
        with duckdb.connect(str(self.settings.database_path)) as connection:
            connection.execute("UPDATE entries SET amount = 11 WHERE entry_id = 1")
        with duckdb.connect(str(self.remote_path)) as connection:
            connection.execute("UPDATE entries SET amount = 12 WHERE entry_id = 1")

        with self.assertRaisesRegex(DatabaseSyncConflict, "changed the same field differently"):
            sync_database_copies(self.settings)

        self.assertEqual([(1, 11, "base")], self._keyed_rows(self.settings.database_path))
        self.assertEqual([(1, 12, "base")], self._keyed_rows(self.remote_path))

    def test_account_and_session_are_available_from_another_computer_copy(self) -> None:
        first_store = AccountStore(self.data_dir, iterations=1_000)
        first_account = first_store.create("alex", "a secure long password")
        sync_database_copies(self.settings)
        first_store.save_session("f" * 64, first_account, 4_000_000_000)
        sync_database_copies(self.settings)

        second_data_dir = self.data_dir.parent / "other-computer"
        second_data_dir.mkdir()
        (second_data_dir / "database-sync.json").write_text(
            json.dumps({"remote_path": str(self.remote_path)}), encoding="utf-8"
        )
        second_settings = LocalSettings(data_dir=second_data_dir)
        self.assertEqual("remote_to_local", sync_database_copies(second_settings).action)
        second_store = AccountStore(second_data_dir, iterations=1_000)

        self.assertEqual(first_account.user_id, second_store.load().user_id)
        self.assertTrue(second_store.authenticate("alex", "a secure long password"))
        self.assertTrue(second_store.session_is_valid("f" * 64, 1))

    def test_unavailable_remote_keeps_local_database_usable(self) -> None:
        unavailable = self.data_dir / "finance.duckdb"
        self._create_database(unavailable, (1,))
        config = self.data_dir / "database-sync.json"
        config.write_text(
            json.dumps(
                {"remote_path": str(self.data_dir / "unmounted" / "finance.duckdb")}
            ),
            encoding="utf-8",
        )

        result = sync_database_copies(self.settings)

        self.assertEqual("remote_unavailable", result.action)
        self.assertEqual([1], self._values(unavailable))

    def test_offline_account_checks_do_not_create_empty_database_before_remote_returns(self) -> None:
        mount_dir = self.data_dir.parent / "not-mounted-yet"
        remote_path = mount_dir / "finance.duckdb"
        (self.data_dir / "database-sync.json").write_text(
            json.dumps({"remote_path": str(remote_path)}), encoding="utf-8"
        )
        staging_path = self.data_dir.parent / "staging.duckdb"
        self._create_database(staging_path, (1,))

        result = sync_database_copies(self.settings)
        self.assertEqual("remote_unavailable", result.action)

        store = AccountStore(self.data_dir, iterations=1_000)
        self.assertIsNone(store.load())
        self.assertFalse(store.is_configured())
        self.assertFalse(store.session_is_valid("a" * 64, 1))
        self.assertFalse(self.settings.database_path.exists())

        mount_dir.mkdir()
        remote_path.write_bytes(staging_path.read_bytes())
        result = sync_database_copies(self.settings)

        self.assertEqual("remote_to_local", result.action)
        self.assertEqual([1], self._values(self.settings.database_path))


if __name__ == "__main__":
    unittest.main()
