from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from streamlit.testing.v1 import AppTest

from scripts.date_presets import DATE_PRESETS, preset_range
from scripts.local_accounts import ACCOUNT_FILE_NAME, AccountStore
from scripts.local_ingestion import (
    ACCOUNT_FOLDERS_ENV,
    LocalIngestionPipeline,
    LocalSettings,
)


DASHBOARD = Path(__file__).resolve().parent / "local_dashboard.py"
DATE_RANGE_KEY = "finance_date_range"
AUTH_INPUT_LABELS = {"Username", "PIN", "Confirm PIN"}


def auth_inputs(app: AppTest) -> list:
    return [widget for widget in app.text_input if widget.label in AUTH_INPUT_LABELS]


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
        self.assertFalse(
            any(item.value in {"Create your account", "Log in"} for item in app.subheader)
        )
        self.assertEqual(0, len(auth_inputs(app)))
        self.assertFalse(any(button.label in {"Create account", "Log in"} for button in app.button))
        self.assertTrue(any("Signed in as" in item.value for item in app.caption))
        self.assertTrue(any(button.label == "Log out" for button in app.sidebar.button))

        app.sidebar.button[0].click().run()
        self.assertEqual("Log in", app.subheader[0].value)
        self.assertEqual(2, len(auth_inputs(app)))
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
        self.assertFalse(
            any(item.value in {"Create your account", "Log in"} for item in app.subheader)
        )
        self.assertEqual(0, len(auth_inputs(app)))

    def test_new_browser_session_requires_login(self):
        store = AccountStore(self.data_dir, iterations=1_000)
        store.create("alex", "2468")

        app = self.new_app()
        self.assertEqual("Log in", app.subheader[0].value)
        self.assertEqual(2, len(auth_inputs(app)))
        self.assertEqual(0, len(app.tabs))

        app.text_input[0].input("someone")
        app.text_input[1].input("2468")
        app.button[0].click().run()
        self.assertTrue(any("Incorrect username or PIN" in item.value for item in app.error))

        app.text_input[0].input("alex")
        app.text_input[1].input("2468")
        app.button[0].click().run()
        self.assertEqual("Overview", app.tabs[0].label)
        self.assertFalse(
            any(item.value in {"Create your account", "Log in"} for item in app.subheader)
        )
        self.assertEqual(0, len(auth_inputs(app)))


class DatePresetTests(unittest.TestCase):
    def test_preset_ranges_are_rolling_windows_ending_today(self):
        today = date(2026, 12, 27)
        self.assertEqual((date(2026, 12, 21), today), preset_range("last_week", today))
        self.assertEqual((date(2026, 11, 28), today), preset_range("last_month", today))
        self.assertEqual((date(2026, 9, 29), today), preset_range("last_quarter", today))
        self.assertEqual(
            ["Last week", "Last month", "Last quarter"],
            [label for label, _ in DATE_PRESETS.values()],
        )
        for key in DATE_PRESETS:
            start, end = preset_range(key)
            self.assertEqual(date.today(), end)
            self.assertLessEqual(start, end)

    def test_unknown_preset_is_rejected(self):
        with self.assertRaises(ValueError):
            preset_range("last_year")


class LocalDashboardDateFilterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self._previous_data_dir = os.environ.get("FINANCE_DATA_DIR")
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        self.settings = LocalSettings(data_dir=self.data_dir)
        self.pipeline = LocalIngestionPipeline(self.settings)
        self.pipeline.run_once()
        self.today = date.today()
        rows = [
            (self.today, "Coffee", "-5.50"),
            (self.today - timedelta(days=10), "Lunch", "-12.00"),
            (self.today - timedelta(days=45), "Groceries", "-30.00"),
            (self.today - timedelta(days=120), "Salary", "2500.00"),
        ]
        csv_text = "Date,Description,Amount,Currency\n" + "\n".join(
            f"{when.strftime('%d/%m/%Y')},{description},{amount},AUD"
            for when, description, amount in rows
        ) + "\n"
        account_dir = self.settings.accounts_dir / "everyday"
        account_dir.mkdir(parents=True, exist_ok=True)
        (account_dir / "transactions.csv").write_text(csv_text, encoding="utf-8")
        self.pipeline.run_once()
        AccountStore(self.data_dir, iterations=1_000).create("alex", "2468")

        self.app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        self.app.run()
        self.app.text_input[0].input("alex")
        self.app.text_input[1].input("2468")
        self.app.button[0].click().run()
        self.assertEqual(0, len(self.app.exception))

    def tearDown(self):
        if self._previous_data_dir is None:
            os.environ.pop("FINANCE_DATA_DIR", None)
        else:
            os.environ["FINANCE_DATA_DIR"] = self._previous_data_dir
        self.temp_dir.cleanup()

    def metrics(self) -> dict[str, str]:
        return {metric.label: metric.value for metric in self.app.metric}

    def sidebar_date_input(self):
        matches = [widget for widget in self.app.sidebar.date_input if widget.key == DATE_RANGE_KEY]
        self.assertEqual(1, len(matches))
        return matches[0]

    def click_preset(self, key: str) -> None:
        matches = [button for button in self.app.sidebar.button if button.key == f"date_preset_{key}"]
        self.assertEqual(1, len(matches))
        matches[0].click().run()
        self.assertEqual(0, len(self.app.exception))

    def test_quick_presets_update_date_range_and_metrics(self):
        bounds = (self.today - timedelta(days=120), self.today)
        self.assertEqual(bounds, self.sidebar_date_input().value)
        metrics = self.metrics()
        self.assertEqual("AUD 2,500.00", metrics["Income"])
        self.assertEqual("AUD 47.50", metrics["Expenses"])
        self.assertEqual("AUD 2,452.50", metrics["Net cash flow"])
        self.assertEqual("4", metrics["Transactions"])

        expected = {
            "last_week": (6, "AUD 5.50", "AUD -5.50", "1"),
            "last_month": (29, "AUD 17.50", "AUD -17.50", "2"),
            "last_quarter": (89, "AUD 47.50", "AUD -47.50", "3"),
        }
        for key, (days_back, expenses, net, count) in expected.items():
            self.click_preset(key)
            self.assertEqual(
                (self.today - timedelta(days=days_back), self.today),
                self.sidebar_date_input().value,
            )
            metrics = self.metrics()
            self.assertEqual("AUD 0.00", metrics["Income"])
            self.assertEqual(expenses, metrics["Expenses"])
            self.assertEqual(net, metrics["Net cash flow"])
            self.assertEqual(count, metrics["Transactions"])

        self.click_preset("all")
        self.assertEqual(bounds, self.sidebar_date_input().value)
        self.assertEqual("4", self.metrics()["Transactions"])

    def test_custom_date_range_filters_transactions(self):
        start = self.today - timedelta(days=50)
        end = self.today - timedelta(days=5)
        self.sidebar_date_input().set_value((start, end)).run()
        self.assertEqual(0, len(self.app.exception))
        self.assertEqual((start, end), self.sidebar_date_input().value)
        metrics = self.metrics()
        self.assertEqual("AUD 0.00", metrics["Income"])
        self.assertEqual("AUD 42.00", metrics["Expenses"])
        self.assertEqual("AUD -42.00", metrics["Net cash flow"])
        self.assertEqual("2", metrics["Transactions"])

        self.click_preset("last_week")
        self.assertEqual(
            (self.today - timedelta(days=6), self.today),
            self.sidebar_date_input().value,
        )
        self.assertEqual("1", self.metrics()["Transactions"])

        self.click_preset("all")
        self.assertEqual(
            (self.today - timedelta(days=120), self.today),
            self.sidebar_date_input().value,
        )
        self.assertEqual("4", self.metrics()["Transactions"])


class LocalDashboardAccountsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.skeleton_path = Path(self.temp_dir.name) / "account_folders.json"
        self.skeleton_path.write_text(
            json.dumps({"folders": ["amex_credit_card", "up"]}, indent=2) + "\n",
            encoding="utf-8",
        )
        self._previous_data_dir = os.environ.get("FINANCE_DATA_DIR")
        self._previous_skeleton = os.environ.get(ACCOUNT_FOLDERS_ENV)
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        os.environ[ACCOUNT_FOLDERS_ENV] = str(self.skeleton_path)
        LocalIngestionPipeline(
            LocalSettings(
                data_dir=self.data_dir,
                account_folders=("amex_credit_card", "up"),
            )
        ).run_once()
        AccountStore(self.data_dir, iterations=1_000).create("alex", "2468")

        self.app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        self.app.run()
        self.app.text_input[0].input("alex")
        self.app.text_input[1].input("2468")
        self.app.button[0].click().run()
        self.assertEqual(0, len(self.app.exception))

    def tearDown(self):
        if self._previous_data_dir is None:
            os.environ.pop("FINANCE_DATA_DIR", None)
        else:
            os.environ["FINANCE_DATA_DIR"] = self._previous_data_dir
        if self._previous_skeleton is None:
            os.environ.pop(ACCOUNT_FOLDERS_ENV, None)
        else:
            os.environ[ACCOUNT_FOLDERS_ENV] = self._previous_skeleton
        self.temp_dir.cleanup()

    def account_input(self):
        matches = [widget for widget in self.app.text_input if widget.label == "Account name"]
        self.assertEqual(1, len(matches))
        return matches[0]

    def click_add(self) -> None:
        matches = [button for button in self.app.button if button.label == "Add account"]
        self.assertEqual(1, len(matches))
        matches[0].click().run()
        self.assertEqual(0, len(self.app.exception))

    def test_accounts_tab_adds_folder_and_updates_skeleton(self):
        self.assertIn("Accounts", [tab.label for tab in self.app.tabs])
        self.account_input().input("Everyday Savings")
        self.click_add()

        self.assertTrue((self.data_dir / "accounts" / "everyday_savings").is_dir())
        payload = json.loads(self.skeleton_path.read_text(encoding="utf-8"))
        self.assertEqual(["amex_credit_card", "everyday_savings", "up"], payload["folders"])
        self.assertTrue(any("everyday_savings" in item.value for item in self.app.success))

        self.account_input().input("Everyday  Savings")
        self.click_add()
        self.assertTrue(any("already listed" in item.value for item in self.app.info))
        self.assertEqual(
            ["amex_credit_card", "everyday_savings", "up"],
            json.loads(self.skeleton_path.read_text(encoding="utf-8"))["folders"],
        )

    def test_invalid_account_name_shows_error_and_keeps_skeleton(self):
        self.account_input().input("!!!")
        self.click_add()
        self.assertTrue(
            any("at least one letter or number" in item.value for item in self.app.error)
        )
        self.assertEqual(
            ["amex_credit_card", "up"],
            json.loads(self.skeleton_path.read_text(encoding="utf-8"))["folders"],
        )


if __name__ == "__main__":
    unittest.main()
