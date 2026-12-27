from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

from scripts.local_accounts import ACCOUNT_FILE_NAME, AccountStore
from scripts.local_ingestion import LocalIngestionPipeline, LocalSettings


DASHBOARD = Path(__file__).resolve().parent / "local_dashboard.py"


class LocalDashboardAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self._previous_data_dir = os.environ.get("FINANCE_DATA_DIR")
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        LocalIngestionPipeline(LocalSettings(data_dir=self.data_dir)).run_once()

    def tearDown(self):
        if self._previous_data_dir is None:
            os.environ.pop("FINANCE_DATA_DIR", None)
        else:
            os.environ["FINANCE_DATA_DIR"] = self._previous_data_dir
        self.temp_dir.cleanup()

    def new_app(self) -> AppTest:
        app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        app.run()
        return app

    def test_first_run_creates_account_then_logs_in_and_logs_out(self):
        app = self.new_app()
        self.assertEqual("Create your account", app.subheader[0].value)
        self.assertEqual(3, len(app.text_input))

        app.text_input[0].input("alex")
        app.text_input[1].input("2468")
        app.text_input[2].input("1357")
        app.button[0].click().run()
        self.assertTrue(any("don't match" in item.value for item in app.error))
        self.assertFalse((self.data_dir / ACCOUNT_FILE_NAME).exists())

        app.text_input[0].input("alex")
        app.text_input[1].input("123")
        app.text_input[2].input("123")
        app.button[0].click().run()
        self.assertTrue(any("PIN must be 4 to 12 digits" in item.value for item in app.error))
        self.assertFalse((self.data_dir / ACCOUNT_FILE_NAME).exists())

        app.text_input[0].input("alex")
        app.text_input[1].input("2468")
        app.text_input[2].input("2468")
        app.button[0].click().run()
        self.assertTrue((self.data_dir / ACCOUNT_FILE_NAME).exists())
        self.assertEqual("Overview", app.tabs[0].label)
        # The login/create form must be gone once signed in (not just below the dashboard).
        self.assertEqual(0, len(app.subheader))
        self.assertEqual(0, len(app.text_input))
        self.assertFalse(any(button.label in {"Create account", "Log in"} for button in app.button))
        self.assertTrue(any("Signed in as" in item.value for item in app.caption))
        self.assertTrue(any(button.label == "Log out" for button in app.sidebar.button))

        app.sidebar.button[0].click().run()
        self.assertEqual("Log in", app.subheader[0].value)
        self.assertEqual(2, len(app.text_input))
        self.assertEqual(0, len(app.tabs))
        self.assertTrue(any("Welcome back" in item.value for item in app.markdown))

        app.text_input[0].input("alex")
        app.text_input[1].input("0000")
        app.button[0].click().run()
        self.assertTrue(any("Incorrect username or PIN" in item.value for item in app.error))

        app.text_input[0].input("ALEX")
        app.text_input[1].input("2468")
        app.button[0].click().run()
        self.assertEqual("Overview", app.tabs[0].label)
        self.assertEqual(0, len(app.subheader))
        self.assertEqual(0, len(app.text_input))

    def test_new_browser_session_requires_login(self):
        store = AccountStore(self.data_dir, iterations=1_000)
        store.create("alex", "2468")

        app = self.new_app()
        self.assertEqual("Log in", app.subheader[0].value)
        self.assertEqual(2, len(app.text_input))
        self.assertEqual(0, len(app.tabs))

        app.text_input[0].input("someone")
        app.text_input[1].input("2468")
        app.button[0].click().run()
        self.assertTrue(any("Incorrect username or PIN" in item.value for item in app.error))

        app.text_input[0].input("alex")
        app.text_input[1].input("2468")
        app.button[0].click().run()
        self.assertEqual("Overview", app.tabs[0].label)
        self.assertEqual(0, len(app.subheader))
        self.assertEqual(0, len(app.text_input))


if __name__ == "__main__":
    unittest.main()
