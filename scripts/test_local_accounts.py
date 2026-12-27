from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.local_accounts import (
    ACCOUNT_FILE_NAME,
    AccountExistsError,
    AccountStore,
    normalize_username,
    validate_pin,
)


class LocalAccountsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.store = AccountStore(self.data_dir, iterations=1_000)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_authenticate_and_store_only_pin_hash(self):
        self.assertFalse(self.store.is_configured())
        self.assertIsNone(self.store.load())
        self.assertEqual("", self.store.fingerprint())

        account = self.store.create("  Alex.Smith ", "87654321")

        self.assertEqual("alex.smith", account.username)
        self.assertTrue(self.store.is_configured())
        self.assertTrue(self.store.authenticate("alex.smith", "87654321"))
        self.assertTrue(self.store.authenticate("  ALEX.SMITH ", " 87654321 "))
        self.assertFalse(self.store.authenticate("alex.smith", "87654320"))
        self.assertFalse(self.store.authenticate("someone.else", "87654321"))
        self.assertFalse(self.store.authenticate("alex.smith", None))

        account_file = self.data_dir / ACCOUNT_FILE_NAME
        raw = account_file.read_text(encoding="utf-8")
        stored = json.loads(raw)
        self.assertEqual(1, stored["version"])
        self.assertEqual("alex.smith", stored["username"])
        self.assertEqual(1_000, stored["pin_iterations"])
        self.assertRegex(stored["pin_salt"], r"^[0-9a-f]{32}$")
        self.assertRegex(stored["pin_hash"], r"^[0-9a-f]{64}$")
        self.assertNotIn("87654321", raw)
        self.assertNotIn("pin", {key for key in stored if key != "pin_salt" and key != "pin_hash" and key != "pin_iterations"})

    def test_create_refuses_when_account_already_exists(self):
        self.store.create("alex", "2468")

        with self.assertRaises(AccountExistsError) as ctx:
            self.store.create("someone", "1357")
        self.assertEqual("account_exists", ctx.exception.code)
        self.assertEqual(409, ctx.exception.status)

        self.assertTrue(self.store.authenticate("alex", "2468"))
        self.assertFalse(self.store.authenticate("someone", "1357"))

    def test_validation_rejects_bad_usernames_and_pins(self):
        for bad_username in ("", "ab", "a" * 33, "bad name", "bad@name", "-alex", ".alex", "üser", None, 123):
            with self.subTest(username=bad_username):
                with self.assertRaises(Exception) as ctx:
                    normalize_username(bad_username)
                self.assertEqual("invalid_username", ctx.exception.code)
                self.assertEqual(400, ctx.exception.status)
                with self.assertRaises(Exception):
                    self.store.create(bad_username, "2468")

        for bad_pin in ("", "123", "1234567890123", "12ab", "１２３４", " 12 34", None, 2468):
            with self.subTest(pin=bad_pin):
                with self.assertRaises(Exception) as ctx:
                    validate_pin(bad_pin)
                self.assertEqual("invalid_pin", ctx.exception.code)
                self.assertEqual(400, ctx.exception.status)
                with self.assertRaises(Exception):
                    self.store.create("alex", bad_pin)

        self.assertEqual("alex_1", normalize_username("alex_1"))
        self.assertEqual("123", normalize_username(" 123 "))
        self.assertEqual("123456789012", validate_pin("123456789012"))
        self.assertEqual("0000", validate_pin("0000"))

    def test_fingerprint_changes_when_account_is_recreated_or_pin_changes(self):
        first = self.store.create("alex", "2468")
        self.assertEqual(first.fingerprint, self.store.fingerprint())

        (self.data_dir / ACCOUNT_FILE_NAME).unlink()
        second = self.store.create("alex", "2468")
        self.assertNotEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(second.fingerprint, self.store.fingerprint())

        (self.data_dir / ACCOUNT_FILE_NAME).unlink()
        third = self.store.create("alex", "9999")
        self.assertNotEqual(second.fingerprint, third.fingerprint)
        self.assertFalse(self.store.authenticate("alex", "2468"))
        self.assertTrue(self.store.authenticate("alex", "9999"))

    def test_corrupt_or_malformed_account_file_is_treated_as_unconfigured(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        account_file = self.data_dir / ACCOUNT_FILE_NAME
        account_file.write_text("{broken", encoding="utf-8")
        self.assertIsNone(self.store.load())
        self.assertFalse(self.store.is_configured())

        account_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "username": "alex",
                    "pin_salt": "not-hex",
                    "pin_hash": "also-not-hex",
                    "pin_iterations": 1_000,
                }
            ),
            encoding="utf-8",
        )
        self.assertIsNone(self.store.load())

        account_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "username": "alex",
                    "pin_salt": "0" * 32,
                    "pin_hash": "0" * 64,
                    "pin_iterations": True,
                }
            ),
            encoding="utf-8",
        )
        self.assertIsNone(self.store.load())

        account = self.store.create("alex", "2468")
        self.assertEqual("alex", account.username)
        self.assertTrue(self.store.authenticate("alex", "2468"))

    def test_store_rejects_invalid_iteration_count(self):
        with self.assertRaises(ValueError):
            AccountStore(self.data_dir, iterations=10)
        with self.assertRaises(ValueError):
            AccountStore(self.data_dir, iterations=20_000_000)


if __name__ == "__main__":
    unittest.main()
