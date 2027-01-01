from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import duckdb

from scripts.local_accounts import AccountExistsError, AccountStore, normalize_username, validate_password


PASSWORD = "a secure long password"


class LocalAccountsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.store = AccountStore(self.data_dir, iterations=1_000)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_authenticate_and_store_only_password_hash(self):
        self.assertFalse(self.store.is_configured())
        account = self.store.create("  Alex.Smith ", PASSWORD)

        self.assertEqual("alex.smith", account.username)
        self.assertTrue(account.user_id)
        self.assertTrue(self.store.authenticate("alex.smith", PASSWORD))
        self.assertTrue(self.store.authenticate("  ALEX.SMITH ", PASSWORD))
        self.assertFalse(self.store.authenticate("alex.smith", "incorrect password"))
        self.assertFalse(self.store.authenticate("someone.else", PASSWORD))
        with duckdb.connect(str(self.store.path), read_only=True) as connection:
            stored = connection.execute(
                "SELECT username, password_salt, password_hash, password_iterations "
                "FROM app_users WHERE user_id = ?",
                [account.user_id],
            ).fetchone()
        self.assertEqual("alex.smith", stored[0])
        self.assertRegex(stored[1], r"^[0-9a-f]{32}$")
        self.assertRegex(stored[2], r"^[0-9a-f]{64}$")
        self.assertEqual(1_000, stored[3])
        self.assertNotEqual(PASSWORD, stored[2])
        self.assertFalse((self.data_dir / "account.json").exists())

    def test_create_refuses_a_second_current_account(self):
        self.store.create("alex", PASSWORD)
        with self.assertRaises(AccountExistsError) as ctx:
            self.store.create("someone", "another secure password")
        self.assertEqual("account_exists", ctx.exception.code)
        self.assertTrue(self.store.authenticate("alex", PASSWORD))
        self.assertFalse(self.store.authenticate("someone", "another secure password"))

    def test_username_and_password_validation(self):
        for value in ("", "ab", "a" * 33, "bad name", "bad@name", "-alex", ".alex", "üser", None, 123):
            with self.subTest(username=value):
                with self.assertRaises(Exception) as ctx:
                    normalize_username(value)
                self.assertEqual("invalid_username", ctx.exception.code)
        for value in ("", "short", "x" * 129, None, 2468):
            with self.subTest(password=value):
                with self.assertRaises(Exception) as ctx:
                    validate_password(value)
                self.assertEqual("invalid_password", ctx.exception.code)
                with self.assertRaises(Exception):
                    self.store.create("alex", value)
        self.assertEqual("alex_1", normalize_username("alex_1"))
        self.assertEqual("password with spaces", validate_password("password with spaces"))

    def test_password_change_changes_fingerprint_and_invalidates_session(self):
        account = self.store.create("alex", PASSWORD)
        self.store.save_session("a" * 64, account, 4_000_000_000)
        self.assertTrue(self.store.session_is_valid("a" * 64, 1))
        updated = self.store.change_password("alex", PASSWORD, "a different long password")
        self.assertNotEqual(account.fingerprint, updated.fingerprint)
        self.assertTrue(self.store.authenticate("alex", "a different long password"))
        self.assertFalse(self.store.authenticate("alex", PASSWORD))
        self.assertFalse(self.store.session_is_valid("a" * 64, 1))

    def test_legacy_account_file_migrates_into_shared_database(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        salt = b"x" * 16
        digest = hashlib.pbkdf2_hmac("sha256", b"2468", salt, 1_000).hex()
        (self.data_dir / "account.json").write_text(
            json.dumps({
                "version": 1,
                "username": "alex",
                "pin_salt": salt.hex(),
                "pin_hash": digest,
                "pin_iterations": 1_000,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }),
            encoding="utf-8",
        )
        migrated = self.store.load()
        self.assertIsNotNone(migrated)
        self.assertTrue(self.store.authenticate("alex", "2468"))
        second_store = AccountStore(self.data_dir, iterations=1_000)
        self.assertEqual(migrated.user_id, second_store.load().user_id)

    def test_corrupt_legacy_file_does_not_block_account_creation(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "account.json").write_text("{broken", encoding="utf-8")
        self.assertFalse(self.store.is_configured())
        self.assertFalse(self.store.path.exists())
        account = self.store.create("alex", PASSWORD)
        self.assertEqual("alex", account.username)
        self.assertTrue(self.store.authenticate("alex", PASSWORD))

    def test_read_only_account_checks_do_not_create_missing_database(self):
        self.assertFalse(self.store.path.exists())

        self.assertIsNone(self.store.load())
        self.assertIsNone(self.store.load("alex"))
        self.assertFalse(self.store.is_configured())
        self.assertEqual("", self.store.fingerprint())
        self.assertFalse(self.store.authenticate("alex", PASSWORD))
        self.assertFalse(self.store.session_is_valid("a" * 64, 1))

        self.assertFalse(self.store.path.exists())

    def test_store_rejects_invalid_iteration_count(self):
        with self.assertRaises(ValueError):
            AccountStore(self.data_dir, iterations=10)
        with self.assertRaises(ValueError):
            AccountStore(self.data_dir, iterations=20_000_000)


if __name__ == "__main__":
    unittest.main()
