from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

import duckdb

from scripts import up_bank
from scripts.local_ingestion import LocalDatabase, LocalSettings, _sync_up_if_configured
from scripts.up_bank import (
    UP_API_BASE_URL,
    UP_TOKEN_ENV,
    UP_TOKEN_FILE_ENV,
    UpBankClient,
    UpBankError,
    UpSyncResult,
    find_up_token,
    load_up_token,
    read_sync_state,
    record_up_sync_error,
    sync_up_bank,
    transaction_from_resource,
)


def up_resource(
    transaction_id: str,
    *,
    cents: int,
    description: str = "Merchant",
    status: str = "SETTLED",
    created_at: str = "2026-11-30T10:15:00+11:00",
    settled_at: str = "2026-11-30T10:15:00+11:00",
    transfer_account: str | None = None,
    currency: str = "AUD",
    raw_text: str | None = None,
    message: str | None = None,
    transaction_type: str | None = None,
) -> dict:
    return {
        "type": "transactions",
        "id": transaction_id,
        "attributes": {
            "status": status,
            "rawText": raw_text,
            "description": description,
            "message": message,
            "isCategorizable": True,
            "holdInfo": None,
            "roundUp": None,
            "cashback": None,
            "amount": {
                "currencyCode": currency,
                "value": f"{Decimal(cents) / Decimal(100):.2f}",
                "valueInBaseUnits": cents,
            },
            "foreignAmount": None,
            "cardPurchaseMethod": None,
            "settledAt": settled_at if status == "SETTLED" else None,
            "createdAt": created_at,
            "transactionType": transaction_type,
            "note": None,
            "performingCustomer": None,
            "deepLinkURL": f"up://transaction/{transaction_id}",
        },
        "relationships": {
            "account": {"data": {"type": "accounts", "id": "acct-spending"}},
            "transferAccount": {
                "data": (
                    None
                    if transfer_account is None
                    else {"type": "accounts", "id": transfer_account}
                )
            },
            "category": {"data": None},
            "parentCategory": {"data": None},
            "tags": {"data": []},
            "attachment": {"data": None},
        },
        "links": {"self": f"{UP_API_BASE_URL}/transactions/{transaction_id}"},
    }


class FakeResponse:
    def __init__(self, payload: dict, *, status: int = 200, headers: dict | None = None):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args) -> bool:
        return False


class FakeOpener:
    def __init__(self, responses: list):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, request, timeout=None):
        self.calls.append(
            {
                "url": request.full_url,
                "headers": dict(request.header_items()),
                "timeout": timeout,
            }
        )
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeUpClient:
    def __init__(self, resources: list[dict]):
        self.resources = list(resources)
        self.calls: list[dict] = []

    def iter_transactions(self, *, since=None, until=None, status=None, page_size=100):
        self.calls.append({"since": since, "status": status, "page_size": page_size})
        return iter(self.resources)


def clean_token_env():
    return mock.patch.dict(
        os.environ,
        {UP_TOKEN_ENV: "", UP_TOKEN_FILE_ENV: ""},
        clear=False,
    )


def write_token(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    if os.name == "posix":
        os.chmod(path, 0o600)


class UpBankClientTests(unittest.TestCase):
    def test_iter_transactions_follows_next_page_with_auth_and_filters(self):
        next_link = (
            f"{UP_API_BASE_URL}/transactions?page%5Bafter%5D=abc"
            "&filter%5Bstatus%5D=SETTLED"
        )
        opener = FakeOpener(
            [
                FakeResponse(
                    {
                        "data": [up_resource("tx-1", cents=-100)],
                        "links": {"prev": None, "next": next_link},
                    }
                ),
                FakeResponse(
                    {
                        "data": [up_resource("tx-2", cents=250)],
                        "links": {"prev": next_link, "next": None},
                    }
                ),
            ]
        )
        sleeps: list[float] = []
        client = UpBankClient("up:test-token", opener=opener, sleep=sleeps.append)

        resources = list(
            client.iter_transactions(
                since="2026-11-01T00:00:00Z", status="SETTLED", page_size=50
            )
        )

        self.assertEqual(["tx-1", "tx-2"], [item["id"] for item in resources])
        self.assertEqual([], sleeps)
        self.assertEqual(2, len(opener.calls))
        self.assertEqual(next_link, opener.calls[1]["url"])
        self.assertEqual("Bearer up:test-token", opener.calls[0]["headers"]["Authorization"])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(opener.calls[0]["url"]).query)
        self.assertEqual(["50"], query["page[size]"])
        self.assertEqual(["SETTLED"], query["filter[status]"])
        self.assertEqual(["2026-11-01T00:00:00Z"], query["filter[since]"])

    def test_pagination_link_to_another_host_is_rejected(self):
        opener = FakeOpener(
            [
                FakeResponse(
                    {
                        "data": [],
                        "links": {"prev": None, "next": "https://evil.example/transactions"},
                    }
                )
            ]
        )
        client = UpBankClient("up:test-token", opener=opener, sleep=lambda _: None)

        with self.assertRaises(UpBankError) as context:
            list(client.iter_transactions())

        self.assertIn("different host", str(context.exception))
        self.assertEqual(1, len(opener.calls))

    def test_retries_rate_limit_and_reports_auth_errors_without_leaking_token(self):
        body = json.dumps(
            {"errors": [{"status": "429", "title": "Too Many Requests"}]}
        ).encode("utf-8")
        rate_limited = urllib.error.HTTPError(
            f"{UP_API_BASE_URL}/util/ping",
            429,
            "Too Many Requests",
            {"Retry-After": "2"},
            io.BytesIO(body),
        )
        opener = FakeOpener(
            [
                rate_limited,
                FakeResponse({"meta": {"id": "customer", "statusEmoji": "⚡"}}),
            ]
        )
        sleeps: list[float] = []
        client = UpBankClient(
            "up:super-secret-token", opener=opener, sleep=sleeps.append
        )

        self.assertEqual("⚡", client.ping()["meta"]["statusEmoji"])
        self.assertEqual([2.0], sleeps)
        self.assertEqual(2, len(opener.calls))

        auth_body = json.dumps(
            {"errors": [{"status": "401", "title": "Not Authorized"}]}
        ).encode("utf-8")
        auth_opener = FakeOpener(
            [
                urllib.error.HTTPError(
                    f"{UP_API_BASE_URL}/util/ping",
                    401,
                    "Unauthorized",
                    {},
                    io.BytesIO(auth_body),
                )
            ]
        )
        auth_client = UpBankClient("up:super-secret-token", opener=auth_opener)
        with self.assertRaises(UpBankError) as context:
            auth_client.ping()
        self.assertEqual(401, context.exception.status)
        self.assertIn("Personal Access Token", str(context.exception))
        self.assertNotIn("up:super-secret-token", str(context.exception))

    def test_retries_transient_network_errors(self):
        opener = FakeOpener(
            [
                urllib.error.URLError("temporary failure"),
                urllib.error.URLError("temporary failure"),
                FakeResponse({"meta": {"id": "customer"}}),
            ]
        )
        sleeps: list[float] = []
        client = UpBankClient("up:test-token", opener=opener, sleep=sleeps.append)

        self.assertEqual({"meta": {"id": "customer"}}, client.ping())
        self.assertEqual([1.0, 2.0], sleeps)


class TransactionConversionTests(unittest.TestCase):
    def test_settled_purchase_is_expense_and_uses_created_date(self):
        transaction = transaction_from_resource(
            up_resource(
                "tx-1",
                cents=-5998,
                description="Woolworths Metro",
                created_at="2026-11-30T23:30:00+11:00",
            ),
            "up",
        )

        self.assertIsNotNone(transaction)
        assert transaction is not None
        self.assertEqual(Decimal("59.98"), transaction.amount)
        self.assertEqual("expense", transaction.transaction_type)
        self.assertEqual("AUD", transaction.currency)
        self.assertEqual("up", transaction.account_id)
        self.assertEqual("tx-1", transaction.source_record_id)
        self.assertEqual("posted", transaction.status)
        self.assertEqual(transaction.transaction_date.isoformat(), "2026-11-30")
        self.assertIsNone(transaction.category_input)
        self.assertEqual("Woolworths Metro", transaction.description)
        self.assertEqual("up_bank_api", transaction.raw["source_kind"])

    def test_positive_amount_is_income_and_transfer_is_detected(self):
        income = transaction_from_resource(
            up_resource("tx-2", cents=2500, description="Refund"), "up"
        )
        transfer = transaction_from_resource(
            up_resource("tx-3", cents=-5000, description="Move to saver", transfer_account="saver-1"),
            "up",
        )

        assert income is not None and transfer is not None
        self.assertEqual("income", income.transaction_type)
        self.assertEqual(Decimal("25.00"), income.amount)
        self.assertEqual("transfer", transfer.transaction_type)
        self.assertEqual(Decimal("50.00"), transfer.amount)

    def test_description_fallback_and_invalid_or_skipped_transactions(self):
        fallback = transaction_from_resource(
            up_resource("tx-4", cents=-1200, description="", raw_text="RAW  MERCHANT "), "up"
        )
        held = transaction_from_resource(
            up_resource("tx-5", cents=-100, status="HELD"), "up"
        )
        zero = transaction_from_resource(up_resource("tx-6", cents=0), "up")

        assert fallback is not None
        self.assertEqual("RAW MERCHANT", fallback.description)
        self.assertIsNone(held)
        self.assertIsNone(zero)

        invalid = up_resource("tx-7", cents=-100)
        invalid["attributes"].pop("amount")
        with self.assertRaises(UpBankError):
            transaction_from_resource(invalid, "up")

    def test_value_string_is_used_when_base_units_are_missing(self):
        resource = up_resource("tx-8", cents=1234)
        resource["attributes"]["amount"] = {"currencyCode": "AUD", "value": "12.34"}

        transaction = transaction_from_resource(resource, "up")

        assert transaction is not None
        self.assertEqual(Decimal("12.34"), transaction.amount)
        self.assertEqual("income", transaction.transaction_type)


class UpTokenTests(unittest.TestCase):
    def test_token_file_environment_and_explicit_file_resolution(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            token_path = data_dir / "up_api_token"
            write_token(token_path, "  up:file-token\n")
            explicit_path = Path(temp) / "other_token"
            write_token(explicit_path, "up:explicit-token")

            with clean_token_env():
                self.assertEqual("up:file-token", find_up_token(data_dir))
                self.assertEqual(
                    "up:explicit-token", find_up_token(data_dir, token_file=explicit_path)
                )
                with mock.patch.dict(os.environ, {UP_TOKEN_ENV: "up:env-token"}):
                    self.assertEqual("up:env-token", find_up_token(data_dir))
                with mock.patch.dict(os.environ, {UP_TOKEN_FILE_ENV: str(explicit_path)}):
                    self.assertEqual("up:explicit-token", find_up_token(data_dir))

    def test_missing_and_empty_token_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            with clean_token_env():
                self.assertIsNone(find_up_token(data_dir))
                with self.assertRaises(UpBankError) as context:
                    load_up_token(data_dir)
                self.assertIn("No Up API token", str(context.exception))

            write_token(data_dir / "up_api_token", "  \n")
            with clean_token_env():
                with self.assertRaises(UpBankError) as context:
                    find_up_token(data_dir)
                self.assertIn("empty", str(context.exception))


class UpBankSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.settings = LocalSettings(data_dir=self.data_dir, household_id="home")

    def tearDown(self):
        self.temp_dir.cleanup()

    def query(self, sql: str, params: list | None = None) -> list[tuple]:
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            return connection.execute(sql, params or []).fetchall()

    def test_full_sync_imports_settled_transactions_and_categories(self):
        client = FakeUpClient(
            [
                up_resource("tx-1", cents=-2550, description="Woolworths Metro"),
                up_resource("tx-2", cents=250000, description="Salary Acme"),
                up_resource(
                    "tx-3",
                    cents=-10000,
                    description="Move to Saver",
                    transfer_account="acct-saver",
                ),
                up_resource("tx-4", cents=-900, status="HELD", description="Pending"),
                up_resource("tx-5", cents=0, description="Card verification"),
            ]
        )
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)

        result = sync_up_bank(self.settings, client=client, now=now)

        self.assertEqual("full", result.mode)
        self.assertIsNone(result.since)
        self.assertEqual(5, result.fetched)
        self.assertEqual(3, result.inserted)
        self.assertEqual(0, result.updated)
        self.assertEqual(0, result.unchanged)
        self.assertEqual(0, result.removed)
        self.assertEqual(2, result.skipped)
        self.assertEqual(
            [{"since": None, "status": "SETTLED", "page_size": 100}], client.calls
        )

        rows = self.query(
            """
            SELECT description, transaction_type, amount, category_id, account_id,
                   source_system, status, currency
            FROM v_transactions
            ORDER BY description
            """
        )
        self.assertEqual(
            [
                ("Move to Saver", "transfer", Decimal("100.00"), "transfers", "up", "up_api", "posted", "AUD"),
                ("Salary Acme", "income", Decimal("2500.00"), "salary", "up", "up_api", "posted", "AUD"),
                ("Woolworths Metro", "expense", Decimal("25.50"), "groceries", "up", "up_api", "posted", "AUD"),
            ],
            rows,
        )
        uris = self.query("SELECT DISTINCT source_file_uri FROM transactions")
        self.assertEqual(3, len(uris))
        self.assertTrue(all(uri[0].startswith("api://up_api/") for uri in uris))

        state = read_sync_state(self.data_dir)
        self.assertEqual("2026-12-02T00:00:00Z", state["last_sync_at"])
        self.assertEqual("2026-12-02T00:00:00Z", state["last_full_sync_at"])
        self.assertEqual("full", state["last_mode"])
        self.assertEqual(3, state["last_result"]["inserted"])

    def test_incremental_sync_is_idempotent_and_uses_lookback_window(self):
        first = up_resource("tx-1", cents=-1000, description="Woolworths")
        now1 = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(self.settings, client=FakeUpClient([first]), now=now1)
        before = self.query(
            "SELECT transaction_id, loaded_at FROM transactions WHERE source_record_id = 'tx-1'"
        )[0]

        second = up_resource("tx-2", cents=500, description="Refund")
        client = FakeUpClient([first, second])
        now2 = now1 + timedelta(minutes=5)
        result = sync_up_bank(self.settings, client=client, now=now2)

        self.assertEqual("incremental", result.mode)
        self.assertEqual("2026-11-02T00:00:00Z", result.since)
        self.assertEqual([{"since": "2026-11-02T00:00:00Z", "status": "SETTLED", "page_size": 100}], client.calls)
        self.assertEqual(1, result.inserted)
        self.assertEqual(0, result.updated)
        self.assertEqual(1, result.unchanged)
        after = self.query(
            "SELECT transaction_id, loaded_at FROM transactions WHERE source_record_id = 'tx-1'"
        )[0]
        self.assertEqual(before, after)
        self.assertEqual(2, self.query("SELECT COUNT(*) FROM transactions")[0][0])

        state = read_sync_state(self.data_dir)
        self.assertEqual("2026-12-02T00:05:00Z", state["last_sync_at"])
        self.assertEqual("2026-12-02T00:00:00Z", state["last_full_sync_at"])
        self.assertEqual("incremental", state["last_mode"])

    def test_updated_transaction_keeps_id_and_recalculates_category(self):
        original = up_resource("tx-1", cents=-1000, description="Woolworths")
        now1 = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(self.settings, client=FakeUpClient([original]), now=now1)
        before_id = self.query("SELECT transaction_id FROM transactions")[0][0]

        changed = up_resource("tx-1", cents=-1250, description="Uber Eats")
        result = sync_up_bank(
            self.settings,
            client=FakeUpClient([changed]),
            now=now1 + timedelta(minutes=5),
        )

        self.assertEqual(0, result.inserted)
        self.assertEqual(1, result.updated)
        self.assertEqual(0, result.removed)
        rows = self.query(
            "SELECT transaction_id, description, amount, category_id FROM v_transactions"
        )
        self.assertEqual(
            [(before_id, "Uber Eats", Decimal("12.50"), "dining")],
            rows,
        )

    def test_full_sync_removes_missing_transactions_but_incremental_keeps_them(self):
        tx1 = up_resource("tx-1", cents=-1000, description="Woolworths")
        tx2 = up_resource("tx-2", cents=-1500, description="Uber Eats")
        now1 = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(self.settings, client=FakeUpClient([tx1, tx2]), now=now1)
        self.assertEqual(2, self.query("SELECT COUNT(*) FROM transactions")[0][0])

        incremental = sync_up_bank(
            self.settings,
            client=FakeUpClient([tx1]),
            now=now1 + timedelta(minutes=5),
        )
        self.assertEqual("incremental", incremental.mode)
        self.assertEqual(0, incremental.removed)
        self.assertEqual(2, self.query("SELECT COUNT(*) FROM transactions")[0][0])

        full = sync_up_bank(
            self.settings,
            client=FakeUpClient([tx1]),
            full=True,
            now=now1 + timedelta(minutes=10),
        )
        self.assertEqual("full", full.mode)
        self.assertEqual(1, full.removed)
        self.assertEqual(1, full.unchanged)
        self.assertEqual(
            ["tx-1"],
            [row[0] for row in self.query("SELECT source_record_id FROM transactions")],
        )
        self.assertEqual(
            1,
            self.query("SELECT COUNT(*) FROM transaction_category_assignments")[0][0],
        )
        state = read_sync_state(self.data_dir)
        self.assertEqual("2026-12-02T00:10:00Z", state["last_full_sync_at"])

    def test_invalid_account_id_and_missing_token_are_rejected(self):
        with self.assertRaises(UpBankError):
            sync_up_bank(
                self.settings,
                client=FakeUpClient([]),
                account_id="Not Valid",
            )
        with clean_token_env():
            with self.assertRaises(UpBankError) as context:
                sync_up_bank(self.settings)
        self.assertIn("No Up API token", str(context.exception))

    def test_record_sync_error_preserves_last_success_and_success_clears_it(self):
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(
            self.settings,
            client=FakeUpClient([up_resource("tx-1", cents=-1000)]),
            now=now,
        )
        record_up_sync_error(
            self.data_dir,
            "network\nfailed",
            now=now + timedelta(minutes=5),
        )
        state = read_sync_state(self.data_dir)
        self.assertEqual("2026-12-02T00:00:00Z", state["last_sync_at"])
        self.assertEqual("network failed", state["last_error"])
        self.assertEqual("2026-12-02T00:05:00Z", state["last_error_at"])

        sync_up_bank(
            self.settings,
            client=FakeUpClient([up_resource("tx-1", cents=-1000)]),
            now=now + timedelta(minutes=10),
        )
        state = read_sync_state(self.data_dir)
        self.assertNotIn("last_error", state)
        self.assertNotIn("last_error_at", state)
        self.assertEqual("2026-12-02T00:10:00Z", state["last_sync_at"])


class WatcherIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.settings = LocalSettings(data_dir=self.data_dir, household_id="home")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_helper_skips_without_token_and_records_errors(self):
        with clean_token_env():
            self.assertIsNone(_sync_up_if_configured(self.settings, "up"))

        write_token(self.data_dir / "up_api_token", "up:test-token")
        with clean_token_env(), mock.patch.object(
            up_bank, "sync_up_bank", side_effect=UpBankError("network down")
        ):
            self.assertIsNone(_sync_up_if_configured(self.settings, "up"))
        self.assertEqual("network down", read_sync_state(self.data_dir)["last_error"])

        with clean_token_env(), mock.patch.object(
            up_bank, "find_up_token", side_effect=UpBankError("bad token file")
        ):
            self.assertIsNone(_sync_up_if_configured(self.settings, "up"))
        state = read_sync_state(self.data_dir)
        self.assertEqual("bad token file", state["last_error"])
        self.assertNotIn("last_sync_at", state)

    def test_helper_returns_summary_from_successful_sync(self):
        write_token(self.data_dir / "up_api_token", "up:test-token")
        result = UpSyncResult(
            mode="incremental",
            fetched=1,
            inserted=1,
            updated=0,
            unchanged=0,
            removed=0,
            skipped=0,
            recategorized=1,
            since="2026-11-02T00:00:00Z",
        )
        with clean_token_env(), mock.patch.object(
            up_bank, "sync_up_bank", return_value=result
        ) as mocked:
            summary = _sync_up_if_configured(self.settings, "up")

        self.assertEqual(result.as_dict(), summary)
        mocked.assert_called_once_with(self.settings, "up:test-token", account_id="up")


class UpBankCliTests(unittest.TestCase):
    def test_ping_without_token_prints_actionable_error(self):
        with tempfile.TemporaryDirectory() as temp:
            stderr = io.StringIO()
            stdout = io.StringIO()
            with clean_token_env(), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = up_bank.main(["ping", "--data-dir", temp])

        self.assertEqual(1, code)
        self.assertEqual("", stdout.getvalue())
        self.assertIn("No Up API token", stderr.getvalue())


class UpDriveSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.settings = LocalSettings(data_dir=self.data_dir, household_id="home")

    def tearDown(self):
        self.temp_dir.cleanup()

    def configure_drive(self, data_dir: Path | None = None) -> None:
        target = data_dir or self.data_dir
        target.mkdir(parents=True, exist_ok=True)
        (target / "google-drive.json").write_text(
            json.dumps({"folder_id": "folder-1", "folder_name": "Finance"}),
            encoding="utf-8",
        )

    def test_build_snapshot_contains_complete_up_rows_and_categories(self):
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(
            self.settings,
            client=FakeUpClient(
                [
                    up_resource(
                        "tx-1",
                        cents=-2550,
                        description="Woolworths Metro",
                        created_at="2026-11-30T23:30:00+11:00",
                    ),
                    up_resource("tx-2", cents=250000, description="Salary Acme"),
                ]
            ),
            now=now,
        )

        snapshot = up_bank.build_up_snapshot(self.settings, updated_at=now)

        self.assertEqual(1, snapshot["schema_version"])
        self.assertEqual("home", snapshot["household_id"])
        self.assertEqual("up_api", snapshot["source_system"])
        self.assertEqual("2026-12-02T00:00:00Z", snapshot["updated_at"])
        transactions = {
            item["source_record_id"]: item for item in snapshot["transactions"]
        }
        self.assertEqual({"tx-1", "tx-2"}, set(transactions))
        groceries = transactions["tx-1"]
        self.assertEqual("2026-11-30", groceries["transaction_date"])
        self.assertEqual("Woolworths Metro", groceries["description"])
        self.assertEqual("groceries", groceries["category_id"])
        self.assertEqual("expense", groceries["transaction_type"])
        self.assertEqual("25.50", groceries["amount"])
        self.assertEqual("-25.50", groceries["signed_amount"])
        self.assertEqual("AUD", groceries["currency"])
        self.assertEqual("up", groceries["account_id"])
        self.assertIsInstance(groceries["transaction_id"], str)

    def test_manual_category_override_survives_up_sync_and_round_trips_drive(self):
        source = LocalSettings(
            data_dir=Path(self.temp_dir.name) / "source", household_id="home"
        )
        target_dir = Path(self.temp_dir.name) / "target"
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(
            source,
            client=FakeUpClient(
                [up_resource("tx-1", cents=-1000, description="Woolworths")]
            ),
            now=now,
        )
        with duckdb.connect(str(source.database_path), read_only=True) as connection:
            transaction_id = connection.execute(
                "SELECT transaction_id FROM v_transactions"
            ).fetchone()[0]
        self.assertEqual(
            1,
            LocalDatabase(source).set_category_overrides(
                [(transaction_id, "dining")]
            ),
        )
        sync_up_bank(
            source,
            client=FakeUpClient(
                [
                    up_resource(
                        "tx-1",
                        cents=-1200,
                        description="Woolworths Metro",
                    )
                ]
            ),
            now=now + timedelta(minutes=1),
        )
        with duckdb.connect(str(source.database_path), read_only=True) as connection:
            self.assertEqual(
                "dining",
                connection.execute(
                    "SELECT category_id FROM v_transactions"
                ).fetchone()[0],
            )

        snapshot = up_bank.build_up_snapshot(
            source, updated_at=now + timedelta(minutes=2)
        )
        record = snapshot["transactions"][0]
        self.assertEqual("dining", record["category_override"])
        self.assertEqual("dining", record["category_id"])

        self.configure_drive(target_dir)
        target = LocalSettings(data_dir=target_dir, household_id="home")
        with mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=snapshot
        ):
            first = up_bank.sync_up_from_drive(
                target, now=now + timedelta(minutes=3)
            )
        self.assertTrue(first["synced"])
        self.assertEqual(1, first["category_overrides"])
        with duckdb.connect(str(target.database_path), read_only=True) as connection:
            self.assertEqual(
                [("tx-1", "dining")],
                connection.execute(
                    "SELECT source_record_id, category_id FROM v_transactions"
                ).fetchall(),
            )
            self.assertEqual(
                [("dining",)],
                connection.execute(
                    "SELECT category_id FROM transaction_category_overrides"
                ).fetchall(),
            )
        target_database = LocalDatabase(target)
        matcher = up_bank.load_category_matcher(target.category_rules_path)
        target_database.recategorize_transactions(matcher)
        with duckdb.connect(str(target.database_path), read_only=True) as connection:
            self.assertEqual(
                "dining",
                connection.execute(
                    "SELECT category_id FROM v_transactions"
                ).fetchone()[0],
            )

        self.assertEqual(
            1,
            LocalDatabase(source).set_category_overrides(
                [(transaction_id, "shopping")]
            ),
        )
        updated_snapshot = up_bank.build_up_snapshot(
            source, updated_at=now + timedelta(minutes=4)
        )
        with mock.patch.object(
            up_bank.google_drive,
            "download_up_snapshot",
            return_value=updated_snapshot,
        ):
            second = up_bank.sync_up_from_drive(
                target, now=now + timedelta(minutes=5)
            )
        self.assertTrue(second["synced"])
        with duckdb.connect(str(target.database_path), read_only=True) as connection:
            self.assertEqual(
                "shopping",
                connection.execute(
                    "SELECT category_id FROM v_transactions"
                ).fetchone()[0],
            )

    def test_vendor_category_mapping_round_trips_drive_for_future_transactions(self):
        source = LocalSettings(
            data_dir=Path(self.temp_dir.name) / "vendor-source", household_id="home"
        )
        target_dir = Path(self.temp_dir.name) / "vendor-target"
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(
            source,
            client=FakeUpClient(
                [up_resource("tx-1", cents=-1000, description="Woolworths")]
            ),
            now=now,
        )
        with duckdb.connect(str(source.database_path), read_only=True) as connection:
            transaction_id = connection.execute(
                "SELECT transaction_id FROM v_transactions"
            ).fetchone()[0]
        self.assertEqual(
            1,
            LocalDatabase(source).set_category_overrides([(transaction_id, "dining")]),
        )

        snapshot = up_bank.build_up_snapshot(
            source, updated_at=now + timedelta(minutes=1)
        )
        self.assertEqual(
            [{"vendor_key": "woolworths", "category_id": "dining"}],
            snapshot["vendor_category_overrides"],
        )
        self.configure_drive(target_dir)
        target = LocalSettings(data_dir=target_dir, household_id="home")
        with mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=snapshot
        ):
            pulled = up_bank.sync_up_from_drive(
                target, now=now + timedelta(minutes=2)
            )

        self.assertTrue(pulled["synced"])
        self.assertEqual(1, pulled["vendor_category_overrides"])
        with duckdb.connect(str(target.database_path), read_only=True) as connection:
            self.assertEqual(
                [("woolworths", "dining")],
                connection.execute(
                    "SELECT vendor_key, category_id FROM vendor_category_overrides"
                ).fetchall(),
            )

        (target_dir / "google-drive.json").unlink()
        sync_up_bank(
            target,
            client=FakeUpClient(
                [
                    up_resource("tx-1", cents=-1000, description="Woolworths"),
                    up_resource("tx-2", cents=-800, description="Woolworths"),
                ]
            ),
            now=now + timedelta(minutes=3),
        )
        with duckdb.connect(str(target.database_path), read_only=True) as connection:
            self.assertEqual(
                [("tx-1", "dining"), ("tx-2", "dining")],
                connection.execute(
                    "SELECT source_record_id, category_id FROM v_transactions "
                    "ORDER BY source_record_id"
                ).fetchall(),
            )

    def test_sync_up_from_drive_rejects_invalid_category_override(self):
        snapshot = {
            "schema_version": 1,
            "household_id": "home",
            "source_system": "up_api",
            "updated_at": "2026-12-02T00:00:00Z",
            "transactions": [
                {
                    "source_record_id": "tx-1",
                    "transaction_date": "2026-12-01",
                    "account_id": "up",
                    "description": "Woolworths",
                    "amount": "10.00",
                    "transaction_type": "expense",
                    "currency": "AUD",
                    "category_override": "Not Valid",
                }
            ],
        }
        self.configure_drive()
        with mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=snapshot
        ):
            with self.assertRaises(UpBankError) as context:
                up_bank.sync_up_from_drive(self.settings)

        self.assertIn("category_override", str(context.exception))

    def test_up_sync_uploads_snapshot_and_skips_unchanged_uploads(self):
        self.configure_drive()
        calls: list[dict] = []

        def fake_upload(data_dir, payload, *, service=None):
            calls.append(payload)
            return up_bank.google_drive.DriveUploadResult(
                file_id=f"drive-{len(calls)}",
                sha256="a" * 64,
                modified_time="2026-12-02T00:00:00Z",
                created=len(calls) == 1,
            )

        now1 = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        tx1 = up_resource("tx-1", cents=-1000, description="Woolworths")
        with mock.patch.object(
            up_bank.google_drive, "upload_up_snapshot", side_effect=fake_upload
        ):
            sync_up_bank(
                self.settings, client=FakeUpClient([tx1]), now=now1
            )
            self.assertEqual(1, len(calls))
            self.assertEqual(
                ["tx-1"],
                [item["source_record_id"] for item in calls[0]["transactions"]],
            )
            state = read_sync_state(self.data_dir)
            self.assertEqual("drive-1", state["drive_file_id"])
            self.assertEqual("2026-12-02T00:00:00Z", state["drive_uploaded_at"])
            self.assertEqual(64, len(state["drive_snapshot_sha256"]))

            sync_up_bank(
                self.settings,
                client=FakeUpClient([tx1]),
                now=now1 + timedelta(minutes=5),
            )
            self.assertEqual(1, len(calls))

            tx2 = up_resource("tx-2", cents=-1500, description="Uber Eats")
            sync_up_bank(
                self.settings,
                client=FakeUpClient([tx1, tx2]),
                now=now1 + timedelta(minutes=10),
            )
            self.assertEqual(2, len(calls))
            self.assertEqual(
                {"tx-1", "tx-2"},
                {item["source_record_id"] for item in calls[1]["transactions"]},
            )

    def test_sync_up_from_drive_populates_local_mirror_once(self):
        source = LocalSettings(
            data_dir=Path(self.temp_dir.name) / "source", household_id="home"
        )
        source_now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(
            source,
            client=FakeUpClient(
                [
                    up_resource("tx-1", cents=-1000, description="Woolworths"),
                    up_resource("tx-2", cents=500, description="Refund"),
                ]
            ),
            now=source_now,
        )
        snapshot = up_bank.build_up_snapshot(source, updated_at=source_now)
        self.configure_drive()

        with mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=snapshot
        ):
            first = up_bank.sync_up_from_drive(
                self.settings, now=source_now + timedelta(minutes=5)
            )
            self.assertTrue(first["synced"])
            self.assertEqual(2, first["remote_transactions"])
            second = up_bank.sync_up_from_drive(
                self.settings, now=source_now + timedelta(minutes=10)
            )
            self.assertFalse(second["synced"])
            self.assertEqual("up_to_date", second["reason"])

        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            rows = connection.execute(
                "SELECT source_record_id, description, category_id FROM v_transactions "
                "ORDER BY source_record_id"
            ).fetchall()
        self.assertEqual(
            [
                ("tx-1", "Woolworths", "groceries"),
                ("tx-2", "Refund", "other_income"),
            ],
            rows,
        )
        state = read_sync_state(self.data_dir)
        self.assertEqual(first["sha256"], state["drive_snapshot_sha256"])
        self.assertEqual("2026-12-02T00:05:00Z", state["last_drive_pull_at"])

    def test_drive_upload_failure_surfaces_up_bank_error_and_keeps_local_rows(self):
        self.configure_drive()
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        with mock.patch.object(
            up_bank.google_drive,
            "upload_up_snapshot",
            side_effect=up_bank.google_drive.GoogleDriveError("Drive is unavailable."),
        ):
            with self.assertRaises(UpBankError) as context:
                sync_up_bank(
                    self.settings,
                    client=FakeUpClient([up_resource("tx-1", cents=-1000)]),
                    now=now,
                )

        self.assertIn("Google Drive Up sync failed", str(context.exception))
        self.assertIn("Drive is unavailable", str(context.exception))
        state = read_sync_state(self.data_dir)
        self.assertNotIn("last_sync_at", state)
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(
                1, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            )

    def test_snapshot_hash_ignores_mirror_loaded_at(self):
        first = {
            "schema_version": 1,
            "household_id": "home",
            "source_system": "up_api",
            "updated_at": "2026-01-01T00:00:00Z",
            "transactions": [
                {
                    "transaction_id": "tx-1",
                    "source_record_id": "up-1",
                    "transaction_date": "2026-01-01",
                    "amount": "10.00",
                    "signed_amount": "-10.00",
                    "loaded_at": "2026-01-01T00:00:00Z",
                }
            ],
        }
        second = dict(first)
        second["transactions"] = [
            {**item, "loaded_at": "2040-01-01T00:00:00Z"}
            for item in first["transactions"]
        ]
        first_hash = up_bank._snapshot_content_hash(first)
        second_hash = up_bank._snapshot_content_hash(second)
        self.assertEqual(first_hash, second_hash)

        changed = dict(first)
        changed["transactions"] = [
            {**item, "amount": "999.00", "signed_amount": "-999.00"}
            for item in first["transactions"]
        ]
        self.assertNotEqual(first_hash, up_bank._snapshot_content_hash(changed))

    def test_sync_up_from_drive_rejects_other_household(self):
        other = LocalSettings(
            data_dir=Path(self.temp_dir.name) / "other", household_id="other"
        )
        sync_up_bank(
            other,
            client=FakeUpClient([up_resource("tx-1", cents=-1000)]),
            now=datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
        )
        snapshot = up_bank.build_up_snapshot(other)
        self.configure_drive()

        with mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=snapshot
        ):
            with self.assertRaises(UpBankError) as context:
                up_bank.sync_up_from_drive(self.settings)

        self.assertIn("belongs to household", str(context.exception))

    def test_watcher_pulls_drive_snapshot_even_without_up_token(self):
        self.configure_drive()
        with clean_token_env(), mock.patch.object(
            up_bank,
            "sync_up_from_drive",
            return_value={"synced": True, "reason": "imported"},
        ) as pull:
            result = _sync_up_if_configured(self.settings, "up")

        self.assertIsNone(result)
        pull.assert_called_once_with(self.settings)

    def test_startup_sync_pulls_drive_then_fetches_up(self):
        self.configure_drive()
        write_token(self.data_dir / "up_api_token", "up:test-token")
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        order: list[str] = []
        result = UpSyncResult(
            mode="incremental",
            fetched=1,
            inserted=1,
            updated=0,
            unchanged=0,
            removed=0,
            skipped=0,
            recategorized=1,
            since="2026-11-02T00:00:00Z",
        )

        def fake_pull(settings, **kwargs):
            order.append("pull")
            return {"synced": False, "reason": "up_to_date"}

        def fake_up(settings, token, **kwargs):
            order.append("up")
            return result

        with clean_token_env(), mock.patch.object(
            up_bank, "sync_up_from_drive", side_effect=fake_pull
        ) as pull, mock.patch.object(
            up_bank, "sync_up_bank", side_effect=fake_up
        ) as up_sync:
            outcome = up_bank.sync_all_sources(self.settings, now=now)

        self.assertEqual(["pull", "up"], order)
        pull.assert_called_once_with(self.settings, now=now)
        up_sync.assert_called_once_with(
            self.settings, "up:test-token", account_id="up", now=now
        )
        self.assertEqual(result.as_dict(), outcome["up_sync"])
        self.assertTrue(outcome["token_configured"])
        self.assertEqual([], outcome["errors"])

    def test_startup_sync_uploads_latest_up_snapshot_to_drive(self):
        self.configure_drive()
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        uploads: list[dict] = []

        def fake_upload(data_dir, payload, *, service=None):
            uploads.append(payload)
            return up_bank.google_drive.DriveUploadResult(
                file_id="drive-1",
                sha256="b" * 64,
                modified_time="2026-12-02T00:00:00Z",
                created=True,
            )

        with clean_token_env(), mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=None
        ), mock.patch.object(
            up_bank.google_drive, "upload_up_snapshot", side_effect=fake_upload
        ):
            outcome = up_bank.sync_all_sources(
                self.settings,
                token="up:test-token",
                client=FakeUpClient(
                    [up_resource("tx-1", cents=-1000, description="Woolworths")]
                ),
                now=now,
            )

        self.assertEqual("no_snapshot", outcome["drive_pull"]["reason"])
        self.assertEqual(1, outcome["up_sync"]["inserted"])
        self.assertEqual([], outcome["errors"])
        self.assertEqual(1, len(uploads))
        self.assertEqual(
            ["tx-1"], [item["source_record_id"] for item in uploads[0]["transactions"]]
        )
        state = read_sync_state(self.data_dir)
        self.assertEqual("drive-1", state["drive_file_id"])
        self.assertEqual("2026-12-02T00:00:00Z", state["last_sync_at"])
        self.assertNotIn("last_error", state)

    def test_startup_sync_imports_drive_snapshot_without_token(self):
        source = LocalSettings(
            data_dir=Path(self.temp_dir.name) / "source", household_id="home"
        )
        source_now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        sync_up_bank(
            source,
            client=FakeUpClient(
                [up_resource("tx-1", cents=-1234, description="Woolworths")]
            ),
            now=source_now,
        )
        snapshot = up_bank.build_up_snapshot(source, updated_at=source_now)
        self.configure_drive()

        with clean_token_env(), mock.patch.object(
            up_bank.google_drive, "download_up_snapshot", return_value=snapshot
        ):
            outcome = up_bank.sync_all_sources(
                self.settings, now=source_now + timedelta(minutes=1)
            )

        self.assertFalse(outcome["token_configured"])
        self.assertIsNone(outcome["up_sync"])
        self.assertTrue(outcome["drive_pull"]["synced"])
        self.assertEqual([], outcome["errors"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            rows = connection.execute(
                "SELECT source_record_id, description, category_id FROM v_transactions"
            ).fetchall()
        self.assertEqual([("tx-1", "Woolworths", "groceries")], rows)

    def test_startup_sync_records_combined_errors_without_raising(self):
        self.configure_drive()
        write_token(self.data_dir / "up_api_token", "up:test-token")
        now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)

        with clean_token_env(), mock.patch.object(
            up_bank,
            "sync_up_from_drive",
            side_effect=UpBankError("Google Drive Up sync failed: offline"),
        ), mock.patch.object(
            up_bank, "sync_up_bank", side_effect=UpBankError("network down")
        ):
            outcome = up_bank.sync_all_sources(self.settings, now=now)

        self.assertEqual(2, len(outcome["errors"]))
        state = read_sync_state(self.data_dir)
        self.assertIn("offline", state["last_error"])
        self.assertIn("network down", state["last_error"])
        self.assertEqual("2026-12-02T00:00:00Z", state["last_error_at"])
        self.assertNotIn("last_sync_at", state)

    def test_startup_sync_clears_previous_error_after_successful_pull(self):
        self.configure_drive()
        record_up_sync_error(self.data_dir, "old failure")
        with clean_token_env(), mock.patch.object(
            up_bank,
            "sync_up_from_drive",
            return_value={"synced": False, "reason": "up_to_date"},
        ):
            outcome = up_bank.sync_all_sources(self.settings)

        self.assertEqual([], outcome["errors"])
        state = read_sync_state(self.data_dir)
        self.assertNotIn("last_error", state)
        self.assertNotIn("last_error_at", state)


if __name__ == "__main__":
    unittest.main()
