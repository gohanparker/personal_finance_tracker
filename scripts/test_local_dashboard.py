from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

import duckdb
from streamlit.testing.v1 import AppTest

from scripts import google_drive, up_bank
from scripts.date_presets import DATE_PRESETS, preset_range
from scripts.ingestion_models import ParsedTransaction
from scripts.local_accounts import AccountStore
from scripts.local_ingestion import (
    ACCOUNT_FOLDERS_ENV,
    LocalDatabase,
    LocalIngestionPipeline,
    LocalSettings,
)


DASHBOARD = Path(__file__).resolve().parent / "local_dashboard.py"
DATE_RANGE_KEY = "finance_date_range"
NEW_CATEGORY_OPTION = "__new_category__"
AUTH_INPUT_LABELS = {"Username", "Password", "Confirm password"}
TEST_PASSWORD = "a secure long password"
OTHER_PASSWORD = "another secure long password"


def auth_inputs(app: AppTest) -> list:
    return [widget for widget in app.text_input if widget.label in AUTH_INPUT_LABELS]


def add_shared_account(
    database_path: Path,
    username: str,
    password: str,
    *,
    iterations: int = 1_000,
) -> str:
    username = username.strip().lower()
    salt = hashlib.sha256(f"salt:{username}".encode("utf-8")).digest()[:16]
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    ).hex()
    user_id = f"user-{username}"
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(
            "INSERT INTO app_users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                user_id,
                username,
                username,
                salt.hex(),
                digest,
                iterations,
                "home",
                "2999-01-01T00:00:00+00:00",
                "2999-01-01T00:00:00+00:00",
            ],
        )
    return user_id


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
        app.text_input[1].input(TEST_PASSWORD)
        app.text_input[2].input("a different long password")
        app.button[0].click().run()
        self.assertTrue(any("don't match" in item.value for item in app.error))
        self.assertFalse(AccountStore(self.data_dir).is_configured())

        app.text_input[0].input("alex")
        app.text_input[1].input("short")
        app.text_input[2].input("short")
        app.button[0].click().run()
        self.assertTrue(any("Password must be 12 to 128 characters" in item.value for item in app.error))
        self.assertFalse(AccountStore(self.data_dir).is_configured())

        app.text_input[0].input("alex")
        app.text_input[1].input(TEST_PASSWORD)
        app.text_input[2].input(TEST_PASSWORD)
        app.button[0].click().run()
        self.assertTrue(AccountStore(self.data_dir).is_configured())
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
        app.text_input[1].input("incorrect password")
        app.button[0].click().run()
        self.assertTrue(any("Incorrect username or password" in item.value for item in app.error))

        app.text_input[0].input("ALEX")
        app.text_input[1].input(TEST_PASSWORD)
        app.button[0].click().run()
        self.assertEqual("Overview", app.tabs[0].label)
        self.assertFalse(
            any(item.value in {"Create your account", "Log in"} for item in app.subheader)
        )
        self.assertEqual(0, len(auth_inputs(app)))

    def test_new_browser_session_requires_login(self):
        store = AccountStore(self.data_dir, iterations=1_000)
        store.create("alex", TEST_PASSWORD)

        app = self.new_app()
        self.assertEqual("Log in", app.subheader[0].value)
        self.assertEqual(2, len(auth_inputs(app)))
        self.assertEqual(0, len(app.tabs))

        app.text_input[0].input("someone")
        app.text_input[1].input(TEST_PASSWORD)
        app.button[0].click().run()
        self.assertTrue(any("Incorrect username or password" in item.value for item in app.error))

        app.text_input[0].input("alex")
        app.text_input[1].input(TEST_PASSWORD)
        app.button[0].click().run()
        self.assertEqual("Overview", app.tabs[0].label)
        self.assertFalse(
            any(item.value in {"Create your account", "Log in"} for item in app.subheader)
        )
        self.assertEqual(0, len(auth_inputs(app)))

    def test_second_account_stays_signed_in_and_session_tracks_that_account(self):
        store = AccountStore(self.data_dir, iterations=1_000)
        store.create("alex", TEST_PASSWORD)
        add_shared_account(store.path, "zoe", OTHER_PASSWORD)

        app = self.new_app()
        self.assertEqual("Log in", app.subheader[0].value)
        app.text_input[0].input("zoe")
        app.text_input[1].input(OTHER_PASSWORD)
        app.button[0].click().run()
        self.assertEqual(0, len(app.exception))
        self.assertEqual("Overview", app.tabs[0].label)
        self.assertTrue(
            any("Signed in as **zoe**" in item.value for item in app.sidebar.caption)
        )

        app.run()
        self.assertEqual("Overview", app.tabs[0].label)
        store.change_password("alex", TEST_PASSWORD, "a different long password")
        app.run()
        self.assertEqual("Overview", app.tabs[0].label)

        store.change_password("zoe", OTHER_PASSWORD, "zoe replacement password")
        app.run()
        self.assertEqual("Log in", app.subheader[0].value)
        self.assertEqual(0, len(app.tabs))


class LocalDashboardOfflineStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.data_dir.mkdir()
        self._previous_env = {
            key: os.environ.get(key)
            for key in ("FINANCE_DATA_DIR", "UP_API_TOKEN", "UP_API_TOKEN_FILE")
        }
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        os.environ["UP_API_TOKEN"] = ""
        os.environ["UP_API_TOKEN_FILE"] = ""
        (self.data_dir / "database-sync.json").write_text(
            json.dumps(
                {"remote_path": str(Path(self.temp_dir.name) / "not-mounted-yet" / "finance.duckdb")}
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        for key, value in self._previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def test_offline_startup_does_not_create_empty_database(self):
        app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        app.run()
        self.assertEqual(0, len(app.exception))
        self.assertFalse((self.data_dir / "finance.duckdb").exists())


class DatePresetTests(unittest.TestCase):
    def test_preset_ranges_are_rolling_windows_ending_today(self):
        today = date(2026, 12, 27)
        self.assertEqual((date(2026, 12, 21), today), preset_range("last_week", today))
        self.assertEqual((date(2026, 11, 28), today), preset_range("last_month", today))
        self.assertEqual((date(2026, 9, 29), today), preset_range("last_quarter", today))
        self.assertEqual((date(2025, 12, 28), today), preset_range("last_year", today))
        self.assertEqual(
            [
                "Last week",
                "Last month",
                "Last quarter",
                "Last year",
                "Last cal month",
                "Last cal year",
            ],
            [label for label, _ in DATE_PRESETS.values()],
        )
        for key in ("last_week", "last_month", "last_quarter", "last_year"):
            start, end = preset_range(key)
            self.assertEqual(date.today(), end)
            self.assertLessEqual(start, end)

    def test_calendar_presets_use_previous_completed_periods(self):
        today = date(2026, 12, 27)
        self.assertEqual(
            (date(2026, 11, 1), date(2026, 11, 30)),
            preset_range("last_calendar_month", today),
        )
        self.assertEqual(
            (date(2025, 1, 1), date(2025, 12, 31)),
            preset_range("last_calendar_year", today),
        )
        self.assertEqual(
            (date(2026, 12, 1), date(2026, 12, 31)),
            preset_range("last_calendar_month", date(2027, 1, 1)),
        )
        self.assertEqual(
            (date(2026, 1, 1), date(2026, 12, 31)),
            preset_range("last_calendar_year", date(2027, 1, 1)),
        )
        self.assertEqual(
            (date(2024, 2, 1), date(2024, 2, 29)),
            preset_range("last_calendar_month", date(2024, 3, 15)),
        )

    def test_unknown_preset_is_rejected(self):
        with self.assertRaises(ValueError):
            preset_range("last_decade")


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
        self.rows = [*rows]
        csv_text = "Date,Description,Amount,Currency\n" + "\n".join(
            f"{when.strftime('%d/%m/%Y')},{description},{amount},AUD"
            for when, description, amount in rows
        ) + "\n"
        account_dir = self.settings.accounts_dir / "everyday"
        account_dir.mkdir(parents=True, exist_ok=True)
        (account_dir / "transactions.csv").write_text(csv_text, encoding="utf-8")
        self.pipeline.run_once()
        AccountStore(self.data_dir, iterations=1_000).create("alex", TEST_PASSWORD)

        self.app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        self.app.run()
        self.app.text_input[0].input("alex")
        self.app.text_input[1].input(TEST_PASSWORD)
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

    def heading(self) -> str:
        self.assertEqual(1, len(self.app.title))
        return self.app.title[0].value

    def expected_heading(self, start: date, end: date) -> str:
        if start == end:
            date_range = start.strftime("%d %b %Y")
        else:
            date_range = (
                f"{start.strftime('%d %b %Y')} – {end.strftime('%d %b %Y')}"
            )
        return f"Personal Finance · {date_range}"

    def category_chart_rows(self):
        charts = [
            chart
            for chart in self.app.echarts_chart
            if (chart.key or "").startswith("finance_category_chart_")
        ]
        self.assertEqual(1, len(charts))
        datasets = list(charts[0].datasets.values())
        self.assertEqual(1, len(datasets))
        return datasets[0]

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
        default_start = self.today - timedelta(days=6)
        self.assertEqual(
            (default_start, self.today), self.sidebar_date_input().value
        )
        self.assertEqual(
            self.expected_heading(default_start, self.today), self.heading()
        )
        metrics = self.metrics()
        self.assertEqual("AUD 0.00", metrics["Income"])
        self.assertEqual("AUD 5.50", metrics["Expenses"])
        self.assertEqual("AUD -5.50", metrics["Net cash flow"])
        self.assertEqual("1", metrics["Transactions"])
        rows = self.category_chart_rows()
        self.assertEqual(["uncategorized"], rows["category_id"].tolist())
        self.assertEqual([5.5], rows["amount"].astype(float).tolist())

        expected = {
            "last_week": (6, "AUD 5.50", "AUD -5.50", "1", 5.5),
            "last_month": (29, "AUD 17.50", "AUD -17.50", "2", 17.5),
            "last_quarter": (89, "AUD 47.50", "AUD -47.50", "3", 47.5),
        }
        for key, (days_back, expenses, net, count, chart_total) in expected.items():
            self.click_preset(key)
            start = self.today - timedelta(days=days_back)
            self.assertEqual((start, self.today), self.sidebar_date_input().value)
            self.assertEqual(self.expected_heading(start, self.today), self.heading())
            metrics = self.metrics()
            self.assertEqual("AUD 0.00", metrics["Income"])
            self.assertEqual(expenses, metrics["Expenses"])
            self.assertEqual(net, metrics["Net cash flow"])
            self.assertEqual(count, metrics["Transactions"])
            rows = self.category_chart_rows()
            self.assertEqual(chart_total, float(rows["amount"].sum()))

        self.click_preset("last_year")
        last_year_start = self.today - timedelta(days=364)
        self.assertEqual(
            (last_year_start, self.today), self.sidebar_date_input().value
        )
        self.assertEqual(
            self.expected_heading(last_year_start, self.today), self.heading()
        )
        metrics = self.metrics()
        self.assertEqual("AUD 2,500.00", metrics["Income"])
        self.assertEqual("AUD 47.50", metrics["Expenses"])
        self.assertEqual("4", metrics["Transactions"])
        self.assertEqual(
            47.5, float(self.category_chart_rows()["amount"].sum())
        )

        self.click_preset("all")
        self.assertEqual(bounds, self.sidebar_date_input().value)
        self.assertEqual(self.expected_heading(*bounds), self.heading())
        self.assertEqual("4", self.metrics()["Transactions"])
        self.assertEqual(
            47.5, float(self.category_chart_rows()["amount"].sum())
        )

    def test_custom_date_range_filters_transactions(self):
        start = self.today - timedelta(days=50)
        end = self.today - timedelta(days=5)
        self.sidebar_date_input().set_value((start, end)).run()
        self.assertEqual(0, len(self.app.exception))
        self.assertEqual((start, end), self.sidebar_date_input().value)
        self.assertEqual(self.expected_heading(start, end), self.heading())
        metrics = self.metrics()
        self.assertEqual("AUD 0.00", metrics["Income"])
        self.assertEqual("AUD 42.00", metrics["Expenses"])
        self.assertEqual("AUD -42.00", metrics["Net cash flow"])
        self.assertEqual("2", metrics["Transactions"])
        self.assertEqual(
            42.0, float(self.category_chart_rows()["amount"].sum())
        )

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

    def test_calendar_quick_ranges_update_overview(self):
        for key in ("last_calendar_month", "last_calendar_year"):
            with self.subTest(key):
                self.click_preset(key)
                start, end = preset_range(key)
                self.assertEqual(
                    (start, end), self.sidebar_date_input().value
                )
                self.assertEqual(self.expected_heading(start, end), self.heading())
                selected_amounts = [
                    float(amount)
                    for when, _description, amount in self.rows
                    if start <= when <= end
                ]
                income = sum(value for value in selected_amounts if value > 0)
                expenses = -sum(value for value in selected_amounts if value < 0)
                metrics = self.metrics()
                self.assertEqual(f"AUD {income:,.2f}", metrics["Income"])
                self.assertEqual(f"AUD {expenses:,.2f}", metrics["Expenses"])
                self.assertEqual(
                    f"AUD {income - expenses:,.2f}", metrics["Net cash flow"]
                )
                self.assertEqual(
                    f"{len(selected_amounts)}", metrics["Transactions"]
                )
                if selected_amounts:
                    self.assertEqual(
                        expenses,
                        float(self.category_chart_rows()["amount"].sum()),
                    )

    def test_empty_date_range_shows_no_matches_message(self):
        start = self.today + timedelta(days=1)
        end = self.today + timedelta(days=2)
        self.sidebar_date_input().set_value((start, end)).run()
        self.assertEqual(0, len(self.app.exception))
        self.assertEqual(self.expected_heading(start, end), self.heading())
        self.assertEqual("0", self.metrics()["Transactions"])
        messages = [item.value for item in self.app.info]
        self.assertTrue(
            any("No transactions match the selected filters." in value for value in messages)
        )
        self.assertFalse(any("Drop a bank CSV" in value for value in messages))

    def test_login_resets_date_range_to_last_week(self):
        self.click_preset("last_quarter")
        self.assertEqual(
            (self.today - timedelta(days=89), self.today),
            self.sidebar_date_input().value,
        )

        logout_buttons = [
            button for button in self.app.sidebar.button if button.label == "Log out"
        ]
        self.assertEqual(1, len(logout_buttons))
        logout_buttons[0].click().run()
        self.assertEqual(0, len(self.app.exception))
        self.assertEqual("Log in", self.app.subheader[0].value)

        self.app.text_input[0].input("alex")
        self.app.text_input[1].input(TEST_PASSWORD)
        login_buttons = [
            button for button in self.app.button if button.label == "Log in"
        ]
        self.assertEqual(1, len(login_buttons))
        login_buttons[0].click().run()
        self.assertEqual(0, len(self.app.exception))
        default_start = self.today - timedelta(days=6)
        self.assertEqual(
            (default_start, self.today), self.sidebar_date_input().value
        )
        self.assertEqual(
            self.expected_heading(default_start, self.today), self.heading()
        )
        self.assertEqual("1", self.metrics()["Transactions"])

        self.click_preset("last_month")
        self.assertEqual(
            (self.today - timedelta(days=29), self.today),
            self.sidebar_date_input().value,
        )
        self.assertEqual("2", self.metrics()["Transactions"])


class LocalDashboardCategoryDrilldownTests(unittest.TestCase):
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
            (self.today, "Woolworths", "-30.00", "AUD"),
            (self.today - timedelta(days=1), "Uber Eats", "-20.00", "AUD"),
            (self.today - timedelta(days=10), "Bunnings", "-15.00", "AUD"),
            (self.today - timedelta(days=45), "Coles", "-25.00", "AUD"),
            (self.today, "Salary", "2500.00", "AUD"),
        ]
        csv_text = "Date,Description,Amount,Currency\n" + "\n".join(
            f"{when.strftime('%d/%m/%Y')},{description},{amount},{currency}"
            for when, description, amount, currency in rows
        ) + "\n"
        account_dir = self.settings.accounts_dir / "everyday"
        account_dir.mkdir(parents=True, exist_ok=True)
        (account_dir / "transactions.csv").write_text(csv_text, encoding="utf-8")
        self.pipeline.run_once()
        AccountStore(self.data_dir, iterations=1_000).create("alex", TEST_PASSWORD)

        self.app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        self.app.run()
        self.app.text_input[0].input("alex")
        self.app.text_input[1].input(TEST_PASSWORD)
        self.app.button[0].click().run()
        self.assertEqual(0, len(self.app.exception))
        all_dates = [
            button
            for button in self.app.sidebar.button
            if button.key == "date_preset_all"
        ]
        self.assertEqual(1, len(all_dates))
        all_dates[0].click().run()
        self.assertEqual(0, len(self.app.exception))

    def tearDown(self):
        if self._previous_data_dir is None:
            os.environ.pop("FINANCE_DATA_DIR", None)
        else:
            os.environ["FINANCE_DATA_DIR"] = self._previous_data_dir
        self.temp_dir.cleanup()

    def category_chart(self):
        matches = [
            chart
            for chart in self.app.echarts_chart
            if (chart.key or "").startswith("finance_category_chart_")
        ]
        self.assertEqual(1, len(matches))
        return matches[0]

    def chart_rows(self):
        datasets = list(self.category_chart().datasets.values())
        self.assertEqual(1, len(datasets))
        return datasets[0]

    def drilldown_frame(self):
        drilldown_columns = {
            "transaction_date",
            "account_id",
            "description",
            "counterparty",
            "category_id",
            "amount",
            "currency",
        }
        frames = [
            frame.value
            for frame in self.app.dataframe
            if set(frame.value.columns) == drilldown_columns
        ]
        return frames[0] if frames else None

    def drilldown_editor(self):
        editors = [
            editor
            for editor in self.app.data_editor
            if set(editor.value.columns)
            == {
                "transaction_date",
                "account_id",
                "description",
                "counterparty",
                "category_id",
                "amount",
                "currency",
            }
        ]
        self.assertEqual(1, len(editors))
        return editors[0]

    def select_chart_index(self, index: int) -> None:
        chart = self.category_chart()
        self.app.session_state[chart.key] = {
            "selection": {
                "selected": [{"data_indices": [index]}],
                "areas": [],
            }
        }
        self.app.run()
        self.assertEqual(0, len(self.app.exception))

    def clear_chart_selection(self) -> None:
        chart = self.category_chart()
        self.app.session_state[chart.key] = {
            "selection": {"selected": [], "areas": []}
        }
        self.app.run()
        self.assertEqual(0, len(self.app.exception))

    def test_chart_category_click_lists_matching_transactions(self):
        self.assertFalse(
            any(box.label == "Drill into category" for box in self.app.selectbox)
        )
        chart = self.category_chart()
        self.assertEqual(1, len(chart.spec["series"]))
        self.assertEqual("single", chart.spec["series"][0]["selectedMode"])
        rows = self.chart_rows()
        self.assertEqual(["groceries", "dining", "housing"], rows["category_id"].tolist())
        self.assertEqual([55.0, 20.0, 15.0], rows["amount"].astype(float).tolist())
        self.assertIsNone(self.drilldown_frame())

        self.select_chart_index(0)
        self.assertTrue(
            any(
                "2 transaction(s)" in item.value and "AUD 55.00" in item.value
                for item in self.app.caption
            )
        )
        frame = self.drilldown_frame()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(["Woolworths", "Coles"], frame["description"].tolist())
        self.assertEqual([30.0, 25.0], frame["amount"].astype(float).tolist())
        editor = self.drilldown_editor()
        self.assertEqual("fixed", editor.editing_mode)
        self.assertEqual(["groceries", "groceries"], editor.value["category_id"].tolist())

        self.select_chart_index(1)
        frame = self.drilldown_frame()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(["Uber Eats"], frame["description"].tolist())
        self.assertTrue(any("AUD 20.00" in item.value for item in self.app.caption))

        self.clear_chart_selection()
        self.assertIsNone(self.drilldown_frame())

    def test_reassign_category_from_drilldown_updates_chart_and_persists(self):
        self.select_chart_index(0)
        editor = self.drilldown_editor()
        self.app.session_state[editor.key] = {
            "edited_rows": {0: {"category_id": "dining"}},
            "added_rows": [],
            "deleted_rows": [],
        }
        self.app.run()
        self.assertEqual(0, len(self.app.exception))
        self.assertTrue(
            any("Updated the category" in item.value for item in self.app.success)
        )

        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
        self.assertEqual("dining", categories["Woolworths"])
        rows = self.chart_rows()
        self.assertEqual(["dining", "groceries", "housing"], rows["category_id"].tolist())
        self.assertEqual([50.0, 25.0, 15.0], rows["amount"].astype(float).tolist())
        frame = self.drilldown_frame()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(["Coles"], frame["description"].tolist())

        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            category = connection.execute(
                "SELECT category_id FROM v_transactions WHERE description = 'Woolworths'"
            ).fetchone()[0]
        self.assertEqual("dining", category)

    def new_category_form(self):
        inputs = [
            widget
            for widget in self.app.text_input
            if widget.label == "New category name"
        ]
        buttons = [
            button
            for button in self.app.button
            if button.label == "Create category and assign"
        ]
        self.assertEqual(1, len(inputs))
        self.assertEqual(1, len(buttons))
        return inputs[0], buttons[0]

    def test_reassign_category_can_create_new_category_on_the_fly(self):
        self.select_chart_index(0)
        editor = self.drilldown_editor()
        self.app.session_state[editor.key] = {
            "edited_rows": {0: {"category_id": NEW_CATEGORY_OPTION}},
            "added_rows": [],
            "deleted_rows": [],
        }
        self.app.run()
        self.assertEqual(0, len(self.app.exception))
        name_input, submit_button = self.new_category_form()
        name_input.input("Pet Care")
        submit_button.click().run()
        self.assertEqual(0, len(self.app.exception))
        self.assertTrue(
            any("Updated the category" in item.value for item in self.app.success)
        )

        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            categories = dict(
                connection.execute(
                    "SELECT description, category_id FROM v_transactions"
                ).fetchall()
            )
            vendor_categories = connection.execute(
                "SELECT vendor_key, category_id FROM vendor_category_overrides"
            ).fetchall()
        self.assertEqual("pet_care", categories["Woolworths"])
        self.assertEqual("groceries", categories["Coles"])
        self.assertEqual([("woolworths", "pet_care")], vendor_categories)
        rows = self.chart_rows()
        self.assertEqual(
            ["pet_care", "groceries", "dining", "housing"],
            rows["category_id"].tolist(),
        )

    def test_invalid_new_category_shows_error_without_changing_transactions(self):
        self.select_chart_index(0)
        editor = self.drilldown_editor()
        self.app.session_state[editor.key] = {
            "edited_rows": {0: {"category_id": NEW_CATEGORY_OPTION}},
            "added_rows": [],
            "deleted_rows": [],
        }
        self.app.run()
        self.assertEqual(0, len(self.app.exception))
        name_input, submit_button = self.new_category_form()
        name_input.input("!!!")
        submit_button.click().run()
        self.assertEqual(0, len(self.app.exception))
        self.assertTrue(
            any("Could not create category" in item.value for item in self.app.error)
        )
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            category = connection.execute(
                "SELECT category_id FROM v_transactions WHERE description = 'Woolworths'"
            ).fetchone()[0]
        self.assertEqual("groceries", category)

    def test_drilldown_renders_running_sum_for_selected_cells(self):
        self.select_chart_index(0)
        summaries = [
            element
            for element in self.app.html
            if "data-finance-selection-summary" in element.value
        ]
        self.assertEqual(1, len(summaries))
        summary = summaries[0]
        self.assertTrue(summary.proto.unsafe_allow_javascript)
        self.assertIn('data-currency="AUD"', summary.value)
        self.assertIn(
            "st-key-finance_category_drilldown",
            summary.value,
        )

        self.clear_chart_selection()
        self.assertFalse(
            any(
                "data-finance-selection-summary" in element.value
                for element in self.app.html
            )
        )

    def test_clear_selection_button_resets_drilldown(self):
        self.select_chart_index(0)
        clear_buttons = [button for button in self.app.button if button.label == "Clear selection"]
        self.assertEqual(1, len(clear_buttons))
        clear_buttons[0].click().run()
        self.assertEqual(0, len(self.app.exception))
        self.assertIsNone(self.drilldown_frame())
        self.assertFalse(any(button.label == "Clear selection" for button in self.app.button))

    def test_drilldown_selection_survives_or_resets_with_date_filters(self):
        self.select_chart_index(1)
        self.app.sidebar.button(key="date_preset_last_week").click().run()
        self.assertEqual(0, len(self.app.exception))
        frame = self.drilldown_frame()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(["Uber Eats"], frame["description"].tolist())

        self.app.sidebar.button(key="date_preset_all").click().run()
        self.assertEqual(0, len(self.app.exception))
        frame = self.drilldown_frame()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(["Uber Eats"], frame["description"].tolist())

        self.select_chart_index(2)
        frame = self.drilldown_frame()
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(["Bunnings"], frame["description"].tolist())
        self.app.sidebar.button(key="date_preset_last_week").click().run()
        self.assertEqual(0, len(self.app.exception))
        self.assertIsNone(self.drilldown_frame())

        self.app.sidebar.button(key="date_preset_all").click().run()
        self.assertEqual(0, len(self.app.exception))
        self.assertIsNone(self.drilldown_frame())


class LocalDashboardDatabaseLockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self._previous_data_dir = os.environ.get("FINANCE_DATA_DIR")
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        self.settings = LocalSettings(data_dir=self.data_dir)
        self.pipeline = LocalIngestionPipeline(self.settings)
        self.pipeline.run_once()
        today = date.today().strftime("%d/%m/%Y")
        account_dir = self.settings.accounts_dir / "everyday"
        account_dir.mkdir(parents=True, exist_ok=True)
        (account_dir / "transactions.csv").write_text(
            f"Date,Description,Amount,Currency\n{today},Coffee,-5.50,AUD\n",
            encoding="utf-8",
        )
        self.pipeline.run_once()
        AccountStore(self.data_dir, iterations=1_000).create("alex", TEST_PASSWORD)
        self.app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        self.app.run()
        self.app.text_input[0].input("alex")
        self.app.text_input[1].input(TEST_PASSWORD)
        self.app.button[0].click().run()
        self.assertEqual(0, len(self.app.exception))

    def tearDown(self):
        if self._previous_data_dir is None:
            os.environ.pop("FINANCE_DATA_DIR", None)
        else:
            os.environ["FINANCE_DATA_DIR"] = self._previous_data_dir
        self.temp_dir.cleanup()

    def test_refresh_waits_for_writer_instead_of_showing_lock_warning(self):
        ready = Path(self.temp_dir.name) / "writer_ready"
        writer_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "import duckdb\n"
            "connection = duckdb.connect(sys.argv[1])\n"
            "Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "time.sleep(float(sys.argv[3]))\n"
            "connection.close()\n"
        )
        writer = subprocess.Popen(
            [
                sys.executable,
                "-c",
                writer_code,
                str(self.data_dir / "finance.duckdb"),
                str(ready),
                "0.6",
            ]
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and writer.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists())
            refresh_buttons = [
                button for button in self.app.sidebar.button if button.label == "Refresh now"
            ]
            self.assertEqual(1, len(refresh_buttons))
            refresh_buttons[0].click().run()
            self.assertEqual(0, len(self.app.exception))
            self.assertFalse(
                any(
                    "busy" in warning.value.lower() or "lock" in warning.value.lower()
                    for warning in self.app.warning
                )
            )
            metrics = {metric.label: metric.value for metric in self.app.metric}
            self.assertEqual("1", metrics["Transactions"])
        finally:
            writer.wait(timeout=5)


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
        AccountStore(self.data_dir, iterations=1_000).create("alex", TEST_PASSWORD)

        self.app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        self.app.run()
        self.app.text_input[0].input("alex")
        self.app.text_input[1].input(TEST_PASSWORD)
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


class UpBankStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self._previous_data_dir = os.environ.get("FINANCE_DATA_DIR")
        self._previous_token = os.environ.get("UP_API_TOKEN")
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        os.environ.pop("UP_API_TOKEN", None)
        LocalIngestionPipeline(LocalSettings(data_dir=self.data_dir)).run_once()
        AccountStore(self.data_dir, iterations=1_000).create("alex", TEST_PASSWORD)

    def tearDown(self):
        if self._previous_data_dir is None:
            os.environ.pop("FINANCE_DATA_DIR", None)
        else:
            os.environ["FINANCE_DATA_DIR"] = self._previous_data_dir
        if self._previous_token is None:
            os.environ.pop("UP_API_TOKEN", None)
        else:
            os.environ["UP_API_TOKEN"] = self._previous_token
        self.temp_dir.cleanup()

    def test_sidebar_shows_up_sync_time_and_error(self):
        (self.data_dir / "up_sync_state.json").write_text(
            json.dumps(
                {
                    "last_sync_at": "2026-12-02T00:00:00Z",
                    "last_error": "token expired",
                }
            ),
            encoding="utf-8",
        )
        app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        app.run()
        app.text_input[0].input("alex")
        app.text_input[1].input(TEST_PASSWORD)
        app.button[0].click().run()

        self.assertEqual(0, len(app.exception))
        captions = [item.value for item in app.sidebar.caption]
        self.assertTrue(any("Up Bank synced" in value for value in captions))
        self.assertTrue(any("token expired" in value for value in captions))


class LocalDashboardDriveTests(unittest.TestCase):
    ENV_KEYS = ("FINANCE_DATA_DIR", "UP_API_TOKEN", "UP_API_TOKEN_FILE")

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self._previous_env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ["FINANCE_DATA_DIR"] = str(self.data_dir)
        os.environ["UP_API_TOKEN"] = ""
        os.environ["UP_API_TOKEN_FILE"] = ""
        self.settings = LocalSettings(data_dir=self.data_dir)
        self.pipeline = LocalIngestionPipeline(self.settings)
        self.pipeline.run_once()
        today = date.today().strftime("%d/%m/%Y")
        account_dir = self.settings.accounts_dir / "everyday"
        account_dir.mkdir(parents=True, exist_ok=True)
        (account_dir / "transactions.csv").write_text(
            f"Date,Description,Amount,Currency\n{today},Local Coffee,-5.50,AUD\n",
            encoding="utf-8",
        )
        self.pipeline.run_once()
        database = LocalDatabase(self.settings)
        database.bootstrap()
        database.sync_api_transactions(
            source_system="up_api",
            parser_name="up_bank_api_v1",
            transactions=[
                ParsedTransaction(
                    transaction_date=date.today(),
                    description="Local Old Up",
                    amount=Decimal("12.00"),
                    transaction_type="expense",
                    currency="AUD",
                    account_id="up",
                    source_record_id="local-up-1",
                )
            ],
        )
        AccountStore(self.data_dir, iterations=1_000).create("alex", TEST_PASSWORD)

    def tearDown(self):
        for key, value in self._previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def configure_drive(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "google-drive.json").write_text(
            json.dumps({"folder_id": "folder-1", "folder_name": "Finance"}),
            encoding="utf-8",
        )

    def drive_snapshot(self) -> dict:
        today = date.today().isoformat()
        return {
            "schema_version": 1,
            "household_id": "home",
            "source_system": "up_api",
            "updated_at": "2026-12-30T00:00:00Z",
            "transactions": [
                {
                    "transaction_id": "tx-drive-1",
                    "source_record_id": "drive-up-1",
                    "transaction_date": today,
                    "account_id": "up",
                    "description": "Drive Up Fresh",
                    "counterparty": None,
                    "category_id": "groceries",
                    "transaction_type": "expense",
                    "amount": "20.00",
                    "signed_amount": "-20.00",
                    "currency": "AUD",
                    "status": "posted",
                    "source_system": "up_api",
                    "loaded_at": "2026-12-30T00:00:00Z",
                }
            ],
        }

    def start_app(self) -> AppTest:
        app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
        app.run()
        app.text_input[0].input("alex")
        app.text_input[1].input(TEST_PASSWORD)
        app.button[0].click().run()
        self.assertEqual(0, len(app.exception))
        return app

    @staticmethod
    def descriptions(app: AppTest) -> list[str]:
        found: list[str] = []
        for frame in app.dataframe:
            if "description" in frame.value.columns:
                found.extend(str(value) for value in frame.value["description"].tolist())
        return found

    def test_dashboard_loads_up_rows_from_drive_and_keeps_local_statements(self):
        self.configure_drive()
        snapshot = self.drive_snapshot()

        with mock.patch.object(
            google_drive, "download_up_snapshot", return_value=snapshot
        ):
            app = self.start_app()

        self.assertTrue(
            any("Google Drive" in item.value for item in app.sidebar.caption)
        )
        metrics = {metric.label: metric.value for metric in app.metric}
        self.assertEqual("2", metrics["Transactions"])
        self.assertEqual("AUD 25.50", metrics["Expenses"])
        descriptions = self.descriptions(app)
        self.assertIn("Local Coffee", descriptions)
        self.assertIn("Drive Up Fresh", descriptions)
        self.assertNotIn("Local Old Up", descriptions)

    def test_reassigning_drive_up_category_saves_and_uploads_override(self):
        self.configure_drive()
        snapshot = self.drive_snapshot()
        uploads: list[dict] = []

        def fake_upload(data_dir, payload, *, service=None):
            uploads.append(payload)
            return google_drive.DriveUploadResult(
                file_id="drive-1",
                sha256="c" * 64,
                modified_time="2026-12-30T00:01:00Z",
                created=False,
            )

        with mock.patch.object(
            google_drive, "download_up_snapshot", return_value=snapshot
        ), mock.patch.object(
            google_drive, "upload_up_snapshot", side_effect=fake_upload
        ):
            app = self.start_app()
            chart = [
                item
                for item in app.echarts_chart
                if (item.key or "").startswith("finance_category_chart_")
            ][0]
            app.session_state[chart.key] = {
                "selection": {
                    "selected": [{"data_indices": [0]}],
                    "areas": [],
                }
            }
            app.run()
            self.assertEqual(0, len(app.exception))
            editors = [
                editor
                for editor in app.data_editor
                if "category_id" in editor.value.columns
                and "description" in editor.value.columns
            ]
            self.assertEqual(1, len(editors))
            editor = editors[0]
            row_index = editor.value["description"].tolist().index("Drive Up Fresh")
            app.session_state[editor.key] = {
                "edited_rows": {row_index: {"category_id": "dining"}},
                "added_rows": [],
                "deleted_rows": [],
            }
            app.run()
            self.assertEqual(0, len(app.exception))

        self.assertTrue(
            any("Updated the category" in item.value for item in app.success)
        )
        self.assertEqual(1, len(uploads))
        records = {
            item["source_record_id"]: item for item in uploads[0]["transactions"]
        }
        self.assertEqual("dining", records["drive-up-1"]["category_override"])
        self.assertEqual("dining", records["drive-up-1"]["category_id"])
        with duckdb.connect(str(self.data_dir / "finance.duckdb"), read_only=True) as connection:
            category = connection.execute(
                "SELECT category_id FROM v_transactions "
                "WHERE source_record_id = 'drive-up-1'"
            ).fetchone()[0]
            override = connection.execute(
                "SELECT o.category_id FROM transaction_category_overrides o "
                "JOIN transactions t USING (transaction_id) "
                "WHERE t.source_record_id = 'drive-up-1'"
            ).fetchone()[0]
        self.assertEqual("dining", category)
        self.assertEqual("dining", override)

    def test_dashboard_falls_back_to_local_up_rows_when_drive_unavailable(self):
        self.configure_drive()

        with mock.patch.object(
            google_drive,
            "download_up_snapshot",
            side_effect=google_drive.GoogleDriveError("Drive unavailable"),
        ):
            app = self.start_app()

        warnings = [item.value for item in app.warning]
        self.assertTrue(
            any("Google Drive Up data unavailable" in value for value in warnings)
        )
        self.assertTrue(any("Drive unavailable" in value for value in warnings))
        metrics = {metric.label: metric.value for metric in app.metric}
        self.assertEqual("2", metrics["Transactions"])
        self.assertIn("Local Old Up", self.descriptions(app))

    def test_startup_sync_runs_once_per_dashboard_process(self):
        result = {
            "drive_configured": False,
            "token_configured": False,
            "drive_pull": None,
            "up_sync": None,
            "errors": [],
        }
        with mock.patch.object(
            up_bank, "sync_all_sources", return_value=result
        ) as mocked:
            app = AppTest.from_file(str(DASHBOARD), default_timeout=15)
            app.run()
            self.assertEqual(1, mocked.call_count)
            app.text_input[0].input("alex")
            app.text_input[1].input(TEST_PASSWORD)
            app.button[0].click().run()
            self.assertEqual(0, len(app.exception))
            self.assertEqual(1, mocked.call_count)

            second = AppTest.from_file(str(DASHBOARD), default_timeout=15)
            second.run()
            self.assertEqual(1, mocked.call_count)

    def test_startup_sync_failure_is_recorded_and_dashboard_still_opens(self):
        with mock.patch.object(
            up_bank, "sync_all_sources", side_effect=RuntimeError("sync crashed")
        ):
            app = self.start_app()

        state = json.loads(
            (self.data_dir / "up_sync_state.json").read_text(encoding="utf-8")
        )
        self.assertIn("sync crashed", state["last_error"])
        self.assertTrue(
            any(
                "sync crashed" in item.value for item in app.sidebar.caption
            )
        )


if __name__ == "__main__":
    unittest.main()
