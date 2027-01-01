from __future__ import annotations

import hashlib
import io
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import duckdb

from scripts.local_accounts import ACCOUNT_FILE_NAME, AccountStore
from scripts.local_ingestion import LocalDatabase, LocalIngestionPipeline, LocalSettings
from scripts.mobile_api import (
    DISCOVERY_REQUEST,
    DISCOVERY_SERVICE,
    DiscoveryResponder,
    create_app,
    slugify,
)


VALID_CSV = (
    "Date,Description,Amount,Currency\n"
    "01/08/2026,Coffee,-5.50,AUD\n"
    "02/08/2026,Salary,2500.00,AUD\n"
)
PASSWORD = "correct horse battery staple"
OTHER_PASSWORD = "another secure password"


def add_shared_account(
    database_path: Path,
    username: str,
    password: str,
    *,
    user_id: str | None = None,
    iterations: int = 1_000,
) -> str:
    username = username.strip().lower()
    salt = hashlib.sha256(f"salt:{username}".encode("utf-8")).digest()[:16]
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    ).hex()
    user_id = user_id or f"user-{username}"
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


class MobileApiTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.settings = LocalSettings(data_dir=self.data_dir)
        self.pipeline = LocalIngestionPipeline(self.settings)
        self.store = AccountStore(self.data_dir, iterations=1_000)
        self.store.create("alex", PASSWORD)
        self.app = create_app(self.data_dir, max_upload_mb=2)
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def login(self, password=PASSWORD, client=None, username="alex", **kwargs):
        return (client or self.client).post(
            "/api/login", json={"username": username, "password": password}, **kwargs
        )

    def auth_headers(self, password=PASSWORD, username="alex"):
        response = self.login(password, username=username)
        self.assertEqual(200, response.status_code)
        token = response.get_json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def seed_statement(self):
        statement = self.settings.accounts_dir / "everyday" / "statement.csv"
        statement.parent.mkdir(parents=True, exist_ok=True)
        statement.write_text(VALID_CSV, encoding="utf-8")
        self.pipeline.run_once()

    def upload(self, headers, account="everyday", content=b"Date,Description,Amount\n", name="statement.csv"):
        data = {"account": account}
        if content is not None:
            data["file"] = (io.BytesIO(content), name)
        return self.client.post(
            "/api/upload", data=data, headers=headers, content_type="multipart/form-data"
        )


class MobileApiAuthTests(MobileApiTestCase):
    def test_ping_is_public(self):
        response = self.client.get("/api/ping")

        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertEqual("personal-finance-tracker", payload["service"])
        self.assertEqual(1, payload["api_version"])
        self.assertTrue(payload["account_configured"])
        self.assertIsInstance(payload["hostname"], str)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertEqual("nosniff", response.headers["X-Content-Type-Options"])

    def test_login_rejects_wrong_credentials_and_accepts_correct_ones(self):
        bad_password = self.login("wrong secure password")
        self.assertEqual(401, bad_password.status_code)
        self.assertEqual("invalid_credentials", bad_password.get_json()["error"])

        bad_user = self.login(PASSWORD, username="someone")
        self.assertEqual(401, bad_user.status_code)
        self.assertEqual("invalid_credentials", bad_user.get_json()["error"])

        malformed_username = self.login(PASSWORD, username="bad name!")
        self.assertEqual(401, malformed_username.status_code)
        self.assertEqual("invalid_credentials", malformed_username.get_json()["error"])

        missing = self.client.post("/api/login", json={})
        self.assertEqual(400, missing.status_code)
        self.assertEqual("username_required", missing.get_json()["error"])

        missing_password = self.client.post("/api/login", json={"username": "alex"})
        self.assertEqual(400, missing_password.status_code)
        self.assertEqual("password_required", missing_password.get_json()["error"])

        numeric_password = self.client.post("/api/login", json={"username": "alex", "password": 2468})
        self.assertEqual(400, numeric_password.status_code)
        self.assertEqual("password_required", numeric_password.get_json()["error"])

        malformed = self.client.post("/api/login", data="not json", content_type="text/plain")
        self.assertEqual(400, malformed.status_code)
        self.assertEqual("invalid_request", malformed.get_json()["error"])

        good = self.login(username="  ALEX ")
        self.assertEqual(200, good.status_code)
        payload = good.get_json()
        self.assertTrue(payload["token"])
        self.assertEqual("alex", payload["username"])
        self.assertEqual(self.store.load().user_id, payload["user_id"])
        self.assertEqual("home", payload["household_id"])
        self.assertTrue(payload["expires_at"])
        self.assertEqual("AUD", payload["default_currency"])

    def test_protected_endpoints_require_bearer_token(self):
        for method, path in (
            ("get", "/api/sync"),
            ("post", "/api/logout"),
            ("post", "/api/transactions"),
            ("post", "/api/upload"),
        ):
            with self.subTest(path=path):
                response = getattr(self.client, method)(path)
                self.assertEqual(401, response.status_code)
                self.assertEqual("unauthorized", response.get_json()["error"])

        wrong_scheme = self.client.get(
            "/api/sync", headers={"Authorization": "Basic abc"}
        )
        self.assertEqual(401, wrong_scheme.status_code)

    def test_logout_revokes_token(self):
        headers = self.auth_headers()
        self.assertEqual(200, self.client.get("/api/sync", headers=headers).status_code)

        logout = self.client.post("/api/logout", headers=headers)
        self.assertEqual(200, logout.status_code)
        self.assertEqual("ok", logout.get_json()["status"])

        after = self.client.get("/api/sync", headers=headers)
        self.assertEqual(401, after.status_code)

    def test_session_survives_api_restart_and_is_stored_hashed(self):
        headers = self.auth_headers()
        token = headers["Authorization"].split(" ", 1)[1]
        self.assertNotIn(token, self.store.path.read_bytes().decode("latin1"))
        with duckdb.connect(str(self.store.path), read_only=True) as connection:
            saved = connection.execute(
                "SELECT token_sha256, account_fingerprint FROM app_sessions"
            ).fetchone()
        self.assertEqual(64, len(saved[0]))
        self.assertRegex(saved[1], r"^[0-9a-f]{64}$")

        restarted_app = create_app(self.data_dir, max_upload_mb=2)
        restarted_client = restarted_app.test_client()
        self.assertEqual(200, restarted_client.get("/api/sync", headers=headers).status_code)

        logout = restarted_client.post("/api/logout", headers=headers)
        self.assertEqual(200, logout.status_code)
        third_app = create_app(self.data_dir, max_upload_mb=2)
        self.assertEqual(
            401,
            third_app.test_client().get("/api/sync", headers=headers).status_code,
        )

    def test_changing_password_invalidates_shared_sessions(self):
        headers = self.auth_headers()
        self.store.change_password("alex", PASSWORD, "a replacement strong password")

        client = self.app.test_client()
        self.assertEqual(401, client.get("/api/sync", headers=headers).status_code)
        self.assertEqual(401, client.post("/api/login", json={"username": "alex", "password": PASSWORD}).status_code)
        self.assertEqual(200, client.post("/api/login", json={"username": "alex", "password": "a replacement strong password"}).status_code)

    def test_corrupt_sessions_file_is_ignored(self):
        (self.data_dir / "mobile_sessions.json").write_text("{broken", encoding="utf-8")
        restarted_app = create_app(self.data_dir, max_upload_mb=2)
        client = restarted_app.test_client()
        login = client.post("/api/login", json={"username": "alex", "password": PASSWORD})

        self.assertEqual(200, login.status_code)
        token = login.get_json()["token"]
        self.assertEqual(
            200,
            client.get("/api/sync", headers={"Authorization": f"Bearer {token}"}).status_code,
        )

    def test_old_version_sessions_file_is_ignored(self):
        (self.data_dir / "mobile_sessions.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "pin_fingerprint": "0" * 64,
                    "sessions": [
                        {
                            "token_sha256": "1" * 64,
                            "expires_at": 9_999_999_999,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        restarted_app = create_app(self.data_dir, max_upload_mb=2)
        client = restarted_app.test_client()
        self.assertEqual(
            401,
            client.get("/api/sync", headers={"Authorization": "Bearer stale-token"}).status_code,
        )
        self.assertEqual(200, self.login(PASSWORD, client=client).status_code)

    def test_token_expires(self):
        expired_app = create_app(self.data_dir, token_ttl_seconds=0)
        client = expired_app.test_client()
        response = self.login(PASSWORD, client=client)
        token = response.get_json()["token"]

        sync = client.get("/api/sync", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(401, sync.status_code)

    def test_unknown_endpoint_returns_json_404(self):
        response = self.client.get("/api/nope")
        self.assertEqual(404, response.status_code)
        self.assertEqual("not_found", response.get_json()["error"])
        self.assertEqual("no-store", response.headers["Cache-Control"])

        wrong_method = self.client.get("/api/login")
        self.assertEqual(405, wrong_method.status_code)
        self.assertEqual("method_not_allowed", wrong_method.get_json()["error"])
        self.assertEqual(405, self.client.get("/api/register").status_code)

    def test_login_rate_limit_is_per_client_and_uses_retry_after(self):
        for _ in range(8):
            self.assertEqual(401, self.login("0000").status_code)

        blocked = self.login(PASSWORD)
        self.assertEqual(429, blocked.status_code)
        self.assertEqual("rate_limited", blocked.get_json()["error"])
        self.assertIn("Retry-After", blocked.headers)

        other_client = self.login(PASSWORD, environ_base={"REMOTE_ADDR": "10.0.0.9"})
        self.assertEqual(200, other_client.status_code)

    def test_successful_login_clears_failure_counter(self):
        for _ in range(7):
            self.assertEqual(401, self.login("0000").status_code)
        self.assertEqual(200, self.login(PASSWORD).status_code)

        for _ in range(7):
            self.assertEqual(401, self.login("0000").status_code)
        self.assertEqual(200, self.login(PASSWORD).status_code)

    def test_second_account_login_creates_session_for_authenticated_account(self):
        zoe_id = add_shared_account(self.store.path, "zoe", OTHER_PASSWORD)
        self.assertEqual("alex", self.store.load().username)

        response = self.login(OTHER_PASSWORD, username="zoe")

        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertEqual("zoe", payload["username"])
        self.assertEqual(zoe_id, payload["user_id"])
        token = payload["token"]
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with duckdb.connect(str(self.store.path), read_only=True) as connection:
            saved = connection.execute(
                "SELECT user_id, account_fingerprint FROM app_sessions "
                "WHERE token_sha256 = ?",
                [token_hash],
            ).fetchone()
        self.assertEqual(zoe_id, saved[0])
        self.assertEqual(self.store.load("zoe").fingerprint, saved[1])

        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(200, self.client.get("/api/sync", headers=headers).status_code)
        self.store.change_password("alex", PASSWORD, "a different long password")
        self.assertEqual(200, self.client.get("/api/sync", headers=headers).status_code)


class MobileApiAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.app = create_app(self.data_dir)
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def register(self, username="alex", password=PASSWORD, client=None, **kwargs):
        return (client or self.client).post(
            "/api/register", json={"username": username, "password": password}, **kwargs
        )

    def test_register_creates_account_and_logs_in_while_unconfigured(self):
        self.assertFalse(self.client.get("/api/ping").get_json()["account_configured"])
        self.assertFalse((self.data_dir / ACCOUNT_FILE_NAME).exists())

        not_setup = self.client.post(
            "/api/login", json={"username": "alex", "password": PASSWORD}
        )
        self.assertEqual(409, not_setup.status_code)
        self.assertEqual("account_not_setup", not_setup.get_json()["error"])

        malformed = self.client.post(
            "/api/register", data="not json", content_type="text/plain"
        )
        self.assertEqual(400, malformed.status_code)
        self.assertEqual("invalid_request", malformed.get_json()["error"])

        registered = self.register("  Alex.Smith ", PASSWORD)
        self.assertEqual(201, registered.status_code)
        payload = registered.get_json()
        self.assertTrue(payload["token"])
        self.assertEqual("alex.smith", payload["username"])
        self.assertEqual("home", payload["household_id"])
        self.assertEqual("AUD", payload["default_currency"])
        self.assertTrue(payload["expires_at"])
        self.assertTrue(payload["user_id"])
        self.assertTrue(self.client.get("/api/ping").get_json()["account_configured"])

        database_path = LocalSettings(data_dir=self.data_dir).database_path
        with duckdb.connect(str(database_path), read_only=True) as connection:
            stored = connection.execute(
                "SELECT username, password_salt, password_hash FROM app_users"
            ).fetchone()
        self.assertEqual("alex.smith", stored[0])
        self.assertRegex(stored[1], r"^[0-9a-f]{32}$")
        self.assertRegex(stored[2], r"^[0-9a-f]{64}$")
        self.assertNotEqual(PASSWORD, stored[2])

        headers = {"Authorization": f"Bearer {payload['token']}"}
        self.assertEqual(200, self.client.get("/api/sync", headers=headers).status_code)

        self.assertNotIn(payload["token"], database_path.read_bytes().decode("latin1"))

        duplicate = self.register("other", OTHER_PASSWORD)
        self.assertEqual(409, duplicate.status_code)
        self.assertEqual("account_exists", duplicate.get_json()["error"])

        logged_in = self.client.post(
            "/api/login", json={"username": "ALEX.SMITH", "password": PASSWORD}
        )
        self.assertEqual(200, logged_in.status_code)
        self.assertEqual("alex.smith", logged_in.get_json()["username"])

    def test_register_is_closed_once_an_account_exists(self):
        first = self.register("alex", PASSWORD)
        self.assertEqual(201, first.status_code)

        second = self.register("someone", OTHER_PASSWORD)
        self.assertEqual(409, second.status_code)
        self.assertEqual("account_exists", second.get_json()["error"])

        self.assertTrue(self.app.extensions["finance_accounts"].authenticate("alex", PASSWORD))
        self.assertFalse(self.app.extensions["finance_accounts"].authenticate("someone", OTHER_PASSWORD))

    def test_login_session_is_synced_before_token_is_returned(self):
        shared_dir = Path(self.temp_dir.name) / "shared"
        shared_dir.mkdir()
        remote_database = shared_dir / "finance.duckdb"
        (self.data_dir / "database-sync.json").write_text(
            json.dumps({"remote_path": str(remote_database)}), encoding="utf-8"
        )
        app = create_app(self.data_dir)
        client = app.test_client()

        registered = client.post(
            "/api/register", json={"username": "alex", "password": PASSWORD}
        )
        self.assertEqual(201, registered.status_code)
        registered_token = registered.get_json()["token"]
        with duckdb.connect(str(remote_database), read_only=True) as connection:
            remote_session_count = connection.execute(
                "SELECT COUNT(*) FROM app_sessions"
            ).fetchone()[0]
        self.assertEqual(1, remote_session_count)

        logged_in = client.post(
            "/api/login", json={"username": "alex", "password": PASSWORD}
        )
        self.assertEqual(200, logged_in.status_code)
        login_token = logged_in.get_json()["token"]
        self.assertNotEqual(registered_token, login_token)
        with duckdb.connect(str(remote_database), read_only=True) as connection:
            session_hashes = {
                row[0]
                for row in connection.execute(
                    "SELECT token_sha256 FROM app_sessions"
                ).fetchall()
            }
        self.assertEqual(2, len(session_hashes))

    def test_register_validation_errors_leave_server_unconfigured(self):
        cases = [
            ("short username", {"username": "ab", "password": PASSWORD}, "invalid_username"),
            ("long username", {"username": "a" * 33, "password": PASSWORD}, "invalid_username"),
            ("space username", {"username": "bad name", "password": PASSWORD}, "invalid_username"),
            ("symbol username", {"username": "bad@name", "password": PASSWORD}, "invalid_username"),
            ("numeric username", {"username": 1234, "password": PASSWORD}, "invalid_username"),
            ("missing username", {"password": PASSWORD}, "invalid_username"),
            ("short password", {"username": "alex", "password": "short"}, "invalid_password"),
            ("long password", {"username": "alex", "password": "x" * 129}, "invalid_password"),
            ("numeric password", {"username": "alex", "password": 2468}, "invalid_password"),
            ("missing password", {"username": "alex"}, "invalid_password"),
        ]
        for label, payload, expected_code in cases:
            with self.subTest(label):
                response = self.client.post("/api/register", json=payload)
                self.assertEqual(400, response.status_code)
                self.assertEqual(expected_code, response.get_json()["error"])
        self.assertFalse(self.client.get("/api/ping").get_json()["account_configured"])

    def test_corrupt_legacy_account_file_is_ignored(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / ACCOUNT_FILE_NAME).write_text("{broken", encoding="utf-8")

        self.assertFalse(self.client.get("/api/ping").get_json()["account_configured"])
        self.assertEqual(
            409,
            self.client.post("/api/login", json={"username": "alex", "password": PASSWORD}).status_code,
        )
        registered = self.register("alex", PASSWORD)
        self.assertEqual(201, registered.status_code)
        self.assertTrue(self.client.get("/api/ping").get_json()["account_configured"])

    def test_slugify(self):
        self.assertEqual("amex_platinum", slugify(" Amex  Platinum "))
        self.assertEqual("everyday", slugify("Everyday"))
        self.assertEqual("", slugify("!!!"))


class MobileApiOfflineSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.data_dir = root / "finance"
        self.data_dir.mkdir()
        self.stash_dir = root / "stash"
        self.remote_path = self.stash_dir / "finance.duckdb"
        (self.data_dir / "database-sync.json").write_text(
            json.dumps({"remote_path": str(self.remote_path)}), encoding="utf-8"
        )
        self.settings = LocalSettings(data_dir=self.data_dir)
        self.seed_dir = root / "seed"
        self.seed_dir.mkdir()
        LocalDatabase(LocalSettings(data_dir=self.seed_dir)).bootstrap()
        AccountStore(self.seed_dir, iterations=1_000).create("alex", PASSWORD)

    def tearDown(self):
        self.temp_dir.cleanup()

    def login(self, password=PASSWORD, client=None, username="alex", **kwargs):
        return (client or self.client).post(
            "/api/login", json={"username": username, "password": password}, **kwargs
        )

    def test_offline_checks_do_not_create_empty_database_before_remote_returns(self):
        app = create_app(self.data_dir)
        client = app.test_client()

        self.assertFalse(self.settings.database_path.exists())
        self.assertFalse(client.get("/api/ping").get_json()["account_configured"])
        self.assertFalse(self.settings.database_path.exists())

        offline_login = self.login(password=PASSWORD, client=client)
        self.assertEqual(409, offline_login.status_code)
        self.assertEqual("account_not_setup", offline_login.get_json()["error"])
        self.assertFalse(self.settings.database_path.exists())

        self.stash_dir.mkdir()
        seed_database = self.seed_dir / "finance.duckdb"
        with duckdb.connect(str(seed_database)) as connection:
            connection.execute("CHECKPOINT")
        self.remote_path.write_bytes(seed_database.read_bytes())

        login = self.login(password=PASSWORD, client=client)
        self.assertEqual(200, login.status_code)
        self.assertTrue(self.settings.database_path.exists())
        token = login.get_json()["token"]
        self.assertEqual(
            200,
            client.get(
                "/api/sync", headers={"Authorization": f"Bearer {token}"}
            ).status_code,
        )


class DiscoveryResponderTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"
        self.store = AccountStore(self.data_dir, iterations=1_000)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_responder_reports_service_port_name_and_account_state(self):
        try:
            responder = DiscoveryResponder(
                0,
                api_port=8502,
                account_store=self.store,
                host="127.0.0.1",
                name="Test Laptop",
            ).start()
        except PermissionError:
            self.skipTest("UDP sockets are unavailable in this restricted environment")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(2)
        try:
            wrong = b"NOT_A_DISCOVERY_REQUEST"
            sock.sendto(wrong, ("127.0.0.1", responder.port))
            sock.settimeout(0.3)
            with self.assertRaises(socket.timeout):
                sock.recvfrom(1024)

            sock.settimeout(2)
            sock.sendto(DISCOVERY_REQUEST, ("127.0.0.1", responder.port))
            data, _address = sock.recvfrom(1024)
            payload = json.loads(data.decode("utf-8"))
            self.assertEqual(DISCOVERY_SERVICE, payload["service"])
            self.assertEqual(1, payload["api_version"])
            self.assertEqual(8502, payload["api_port"])
            self.assertFalse(payload["account_configured"])
            self.assertEqual("Test Laptop", payload["name"])

            self.store.create("alex", PASSWORD)
            sock.sendto(DISCOVERY_REQUEST + b"\n", ("127.0.0.1", responder.port))
            data, _address = sock.recvfrom(1024)
            payload = json.loads(data.decode("utf-8"))
            self.assertTrue(payload["account_configured"])
        finally:
            sock.close()
            responder.stop()


class MobileApiSyncTests(MobileApiTestCase):
    def test_sync_without_database_returns_empty_snapshot(self):
        with duckdb.connect(str(self.settings.database_path)) as connection:
            connection.execute("DROP VIEW IF EXISTS mart_ingestion_status")
            connection.execute("DROP VIEW IF EXISTS mart_category_spend")
            connection.execute("DROP VIEW IF EXISTS mart_monthly_cashflow")
            connection.execute("DROP VIEW IF EXISTS v_transactions")
            connection.execute("DROP TABLE IF EXISTS transactions")
        (self.settings.accounts_dir / "Savings Account").mkdir(parents=True, exist_ok=True)

        response = self.client.get("/api/sync", headers=self.auth_headers())

        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        self.assertFalse(payload["initialized"])
        self.assertEqual([], payload["transactions"])
        self.assertEqual([], payload["imports"])
        self.assertIn("savings_account", payload["accounts"])
        self.assertEqual(["AUD"], payload["currencies"])
        self.assertEqual("AUD", payload["default_currency"])
        self.assertEqual("home", payload["household_id"])

    def test_sync_includes_skeleton_account_folders(self):
        app = create_app(
            self.data_dir,
            max_upload_mb=2,
            account_folders=("amex_credit_card", "up"),
        )
        client = app.test_client()
        token = self.login(client=client).get_json()["token"]

        payload = client.get(
            "/api/sync", headers={"Authorization": f"Bearer {token}"}
        ).get_json()

        self.assertTrue((self.data_dir / "accounts" / "amex_credit_card").is_dir())
        self.assertTrue((self.data_dir / "accounts" / "up").is_dir())
        self.assertIn("amex_credit_card", payload["accounts"])
        self.assertIn("up", payload["accounts"])

    def test_create_app_migrates_legacy_inbox_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "finance"
            legacy_statement = data_dir / "Inbox" / "everyday" / "statement.csv"
            legacy_statement.parent.mkdir(parents=True)
            legacy_statement.write_text(VALID_CSV, encoding="utf-8")

            app = create_app(data_dir)
            client = app.test_client()
            login = client.post("/api/register", json={"username": "alex", "password": PASSWORD})
            headers = {"Authorization": f"Bearer {login.get_json()['token']}"}
            payload = client.get("/api/sync", headers=headers).get_json()

            self.assertFalse((data_dir / "Inbox").exists())
            self.assertTrue((data_dir / "accounts" / "everyday" / "statement.csv").exists())
            self.assertIn("everyday", payload["accounts"])

    def test_sync_waits_for_database_lock_instead_of_returning_busy(self):
        self.seed_statement()
        headers = self.auth_headers()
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
                str(self.settings.database_path),
                str(ready),
                "0.5",
            ]
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and writer.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists())
            started = time.monotonic()
            response = self.client.get("/api/sync", headers=headers)
            elapsed = time.monotonic() - started
            self.assertEqual(200, response.status_code)
            self.assertGreaterEqual(elapsed, 0.25)
            self.assertEqual(2, len(response.get_json()["transactions"]))
        finally:
            writer.wait(timeout=5)

    def test_sync_returns_transactions_imports_and_filters(self):
        self.seed_statement()
        headers = self.auth_headers()

        response = self.client.get("/api/sync", headers=headers)

        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        payload = response.get_json()
        self.assertTrue(payload["initialized"])
        self.assertEqual(["everyday"], payload["accounts"])
        self.assertEqual(["AUD"], payload["currencies"])
        self.assertEqual(2, len(payload["transactions"]))
        self.assertEqual("home", payload["household_id"])

        by_description = {row["description"]: row for row in payload["transactions"]}
        coffee = by_description["Coffee"]
        self.assertEqual("everyday", coffee["account_id"])
        self.assertEqual("2026-08-01", coffee["transaction_date"])
        self.assertEqual("expense", coffee["transaction_type"])
        self.assertEqual(-5.5, coffee["signed_amount"])
        self.assertEqual(5.5, coffee["amount"])
        self.assertEqual("AUD", coffee["currency"])
        self.assertEqual("uncategorized", coffee["category_id"])
        self.assertEqual("local_csv", coffee["source_system"])
        self.assertIsInstance(coffee["amount"], float)
        salary = by_description["Salary"]
        self.assertEqual("income", salary["transaction_type"])
        self.assertEqual("salary", salary["category_id"])
        self.assertEqual(2500.0, salary["signed_amount"])

        self.assertEqual(1, len(payload["imports"]))
        self.assertEqual("everyday/statement.csv", payload["imports"][0]["file_name"])
        self.assertEqual("processed", payload["imports"][0]["status"])
        self.assertEqual(2, payload["imports"][0]["transaction_count"])

    def test_other_household_transactions_are_not_exposed(self):
        self.seed_statement()
        other_app = create_app(self.data_dir, household_id="other")
        client = other_app.test_client()
        token = client.post(
            "/api/login", json={"username": "alex", "password": PASSWORD}
        ).get_json()["token"]

        payload = client.get(
            "/api/sync", headers={"Authorization": f"Bearer {token}"}
        ).get_json()

        self.assertEqual([], payload["transactions"])
        self.assertEqual([], payload["imports"])


class MobileApiTransactionTests(MobileApiTestCase):
    def valid_payload(self, **overrides):
        payload = {
            "date": "2026-12-25",
            "description": "Woolworths Metro",
            "amount": 23.45,
            "type": "expense",
            "account": "Everyday",
            "currency": "AUD",
        }
        payload.update(overrides)
        return payload

    def test_queue_transaction_is_imported_by_watcher(self):
        headers = self.auth_headers()

        response = self.client.post(
            "/api/transactions",
            json=self.valid_payload(
                account=" Amex Platinum ",
                description="  Woolworths   Metro ",
                amount="23.45",
            ),
            headers=headers,
        )

        self.assertEqual(202, response.status_code)
        body = response.get_json()
        self.assertEqual("queued", body["status"])
        self.assertEqual("amex_platinum", body["account_id"])
        self.assertEqual("23.45", body["amount"])
        transaction_id = body["transaction_id"]
        entry_path = self.settings.manual_entries_dir / f"{transaction_id}.json"
        self.assertTrue(entry_path.exists())
        entry = json.loads(entry_path.read_text(encoding="utf-8"))
        self.assertEqual("amex_platinum", entry["account_id"])
        self.assertEqual("Woolworths Metro", entry["description"])
        self.assertEqual("23.45", entry["amount"])
        self.assertEqual("home", entry["household_id"])

        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])

        summary = self.pipeline.run_once()

        self.assertEqual(1, summary["manual_added"])
        self.assertFalse(entry_path.exists())
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            row = connection.execute(
                """
                SELECT transaction_id, account_id, description, transaction_type, amount,
                       currency, status, source_system, source_record_id, category_id
                FROM v_transactions
                """
            ).fetchone()
        self.assertEqual(
            (
                transaction_id,
                "amex_platinum",
                "Woolworths Metro",
                "expense",
                23.45,
                "AUD",
                "posted",
                "mobile_manual",
                transaction_id,
                "groceries",
            ),
            (row[0], row[1], row[2], row[3], float(row[4]), row[5], row[6], row[7], row[8], row[9]),
        )

        payload = self.client.get("/api/sync", headers=headers).get_json()
        self.assertEqual(1, len(payload["transactions"]))
        self.assertEqual(transaction_id, payload["transactions"][0]["transaction_id"])
        self.assertEqual("groceries", payload["transactions"][0]["category_id"])
        self.assertIn("amex_platinum", payload["accounts"])

        self.assertEqual(0, self.pipeline.run_once()["manual_added"])

    def test_queue_income_with_explicit_category_and_counterparty(self):
        headers = self.auth_headers()

        response = self.client.post(
            "/api/transactions",
            json=self.valid_payload(
                type="income",
                amount=2500,
                description="Salary",
                account="everyday",
                category="  Bonus Pay ",
                counterparty="  Acme   Pty Ltd ",
            ),
            headers=headers,
        )

        self.assertEqual(202, response.status_code)
        self.pipeline.run_once()
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            row = connection.execute(
                """
                SELECT transaction_type, category_input, category_id, counterparty,
                       signed_amount, source_system
                FROM v_transactions
                """
            ).fetchone()
        self.assertEqual(("income", "bonus_pay", "bonus_pay", "Acme Pty Ltd", 2500.0, "mobile_manual"), tuple(row))

        payload = self.client.get("/api/sync", headers=headers).get_json()
        self.assertEqual("AUD", payload["currencies"][0])
        self.assertIn("everyday", payload["accounts"])

    def test_client_transaction_id_is_used_and_idempotent(self):
        headers = self.auth_headers()
        client_id = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
        payload = self.valid_payload(transaction_id=client_id.upper())

        first = self.client.post("/api/transactions", json=payload, headers=headers)
        self.assertEqual(202, first.status_code)
        self.assertEqual(client_id, first.get_json()["transaction_id"])
        entry_path = self.settings.manual_entries_dir / f"{client_id}.json"
        self.assertTrue(entry_path.exists())
        recorded = json.loads(entry_path.read_text(encoding="utf-8"))
        self.assertEqual(client_id, recorded["transaction_id"])

        self.assertEqual(1, self.pipeline.run_once()["manual_added"])

        # Re-sending the same queue id replaces the entry; the watcher upserts the same row.
        second = self.client.post("/api/transactions", json=payload, headers=headers)
        self.assertEqual(202, second.status_code)
        self.assertEqual(client_id, second.get_json()["transaction_id"])
        self.assertEqual(1, self.pipeline.run_once()["manual_added"])
        with duckdb.connect(str(self.settings.database_path), read_only=True) as connection:
            rows = connection.execute("SELECT transaction_id FROM transactions").fetchall()
        self.assertEqual([(client_id,)], rows)

    def test_validation_errors(self):
        headers = self.auth_headers()
        cases = [
            ("bad transaction id", {"transaction_id": "not-a-uuid"}, "invalid_transaction_id"),
            ("blank transaction id", {"transaction_id": "   "}, "invalid_transaction_id"),
            ("numeric transaction id", {"transaction_id": 42}, "invalid_transaction_id"),
            ("date", {"date": "2026-13-40"}, "invalid_date"),
            ("date format", {"date": "25/12/2026"}, "invalid_date"),
            ("blank description", {"description": "   "}, "invalid_description"),
            ("long description", {"description": "x" * 201}, "invalid_description"),
            ("bad type", {"type": "transfer"}, "invalid_type"),
            ("text amount", {"amount": "abc"}, "invalid_amount"),
            ("negative amount", {"amount": -5}, "invalid_amount"),
            ("zero amount", {"amount": 0}, "invalid_amount"),
            ("tiny amount", {"amount": "0.001"}, "invalid_amount"),
            ("bool amount", {"amount": True}, "invalid_amount"),
            ("huge amount", {"amount": "1000000001"}, "invalid_amount"),
            ("nan amount", {"amount": "nan"}, "invalid_amount"),
            ("blank account", {"account": "!!!"}, "invalid_account"),
            ("missing account", {"account": None}, "invalid_account"),
            ("bad currency", {"currency": "AUDX"}, "invalid_currency"),
            ("symbol category", {"category": "!!!"}, "invalid_category"),
            ("long counterparty", {"counterparty": "x" * 121}, "invalid_counterparty"),
        ]
        for label, overrides, expected_code in cases:
            with self.subTest(label):
                response = self.client.post(
                    "/api/transactions", json=self.valid_payload(**overrides), headers=headers
                )
                self.assertEqual(400, response.status_code)
                self.assertEqual(expected_code, response.get_json()["error"])

        self.assertEqual([], list(self.settings.manual_entries_dir.glob("*.json")))

    def test_non_object_body_is_rejected(self):
        headers = self.auth_headers()
        response = self.client.post("/api/transactions", json=["not", "an", "object"], headers=headers)
        self.assertEqual(400, response.status_code)
        self.assertEqual("invalid_request", response.get_json()["error"])

    def test_transaction_requires_auth(self):
        response = self.client.post("/api/transactions", json=self.valid_payload())
        self.assertEqual(401, response.status_code)
        self.assertEqual([], list(self.settings.manual_entries_dir.glob("*.json")))


class MobileApiUploadTests(MobileApiTestCase):
    def test_upload_saves_to_accounts_folder_and_watcher_imports_it(self):
        headers = self.auth_headers()
        csv_bytes = (
            "Date,Description,Amount,Currency\n"
            "03/08/2026,Metro Coffee,-4.80,AUD\n"
            "04/08/2026,Refund,10.00,AUD\n"
        ).encode("utf-8")

        response = self.upload(
            headers, account="Amex Platinum", content=csv_bytes, name="../../My Statement.CSV"
        )

        self.assertEqual(201, response.status_code)
        body = response.get_json()
        self.assertEqual("queued", body["status"])
        self.assertEqual("amex_platinum", body["account_id"])
        self.assertEqual("amex_platinum/My_Statement.csv", body["file_name"])
        self.assertEqual(len(csv_bytes), body["size_bytes"])
        destination = self.settings.accounts_dir / "amex_platinum" / "My_Statement.csv"
        self.assertTrue(destination.exists())
        self.assertEqual(csv_bytes, destination.read_bytes())
        self.assertEqual([], list((self.data_dir / ".upload_tmp").iterdir()))

        sync = self.client.get("/api/sync", headers=headers).get_json()
        self.assertIn("amex_platinum", sync["accounts"])

        summary = self.pipeline.run_once()
        self.assertEqual(1, summary["processed"])
        payload = self.client.get("/api/sync", headers=headers).get_json()
        self.assertEqual(2, len(payload["transactions"]))
        self.assertTrue(all(row["account_id"] == "amex_platinum" for row in payload["transactions"]))
        self.assertEqual("amex_platinum/My_Statement.csv", payload["imports"][0]["file_name"])

    def test_upload_with_same_name_does_not_overwrite_existing_file(self):
        headers = self.auth_headers()

        first = self.upload(headers, account="everyday", content=b"first", name="statement.csv")
        second = self.upload(headers, account="everyday", content=b"second", name="statement.csv")

        self.assertEqual(201, first.status_code)
        self.assertEqual(201, second.status_code)
        self.assertEqual("everyday/statement.csv", first.get_json()["file_name"])
        self.assertEqual("everyday/statement_1.csv", second.get_json()["file_name"])
        self.assertEqual(b"first", (self.settings.accounts_dir / "everyday" / "statement.csv").read_bytes())
        self.assertEqual(b"second", (self.settings.accounts_dir / "everyday" / "statement_1.csv").read_bytes())

    def test_upload_validation_errors(self):
        headers = self.auth_headers()

        bad_account = self.upload(headers, account="!!!")
        self.assertEqual(400, bad_account.status_code)
        self.assertEqual("invalid_account", bad_account.get_json()["error"])

        missing_file = self.client.post(
            "/api/upload", data={"account": "everyday"}, headers=headers,
            content_type="multipart/form-data",
        )
        self.assertEqual(400, missing_file.status_code)
        self.assertEqual("file_required", missing_file.get_json()["error"])

        bad_extension = self.upload(headers, name="statement.docx", content=b"hello")
        self.assertEqual(400, bad_extension.status_code)
        self.assertEqual("unsupported_file_type", bad_extension.get_json()["error"])

        empty = self.upload(headers, content=b"")
        self.assertEqual(400, empty.status_code)
        self.assertEqual("file_empty", empty.get_json()["error"])

        self.assertEqual([], list((self.settings.accounts_dir / "everyday").glob("*")) if (self.settings.accounts_dir / "everyday").exists() else [])

    def test_upload_size_limit_and_cleanup(self):
        headers = self.auth_headers()
        oversized = b"x" * (2 * 1024 * 1024 + 10)

        response = self.upload(headers, content=oversized)

        self.assertEqual(413, response.status_code)
        self.assertEqual("file_too_large", response.get_json()["error"])
        self.assertEqual([], list((self.data_dir / ".upload_tmp").iterdir()))
        target_dir = self.settings.accounts_dir / "everyday"
        self.assertFalse(target_dir.exists() and any(target_dir.iterdir()))

        way_too_large = b"x" * (5 * 1024 * 1024)
        response = self.upload(headers, content=way_too_large)
        self.assertEqual(413, response.status_code)
        self.assertEqual("file_too_large", response.get_json()["error"])
        self.assertEqual([], list((self.data_dir / ".upload_tmp").iterdir()))

    def test_upload_requires_auth(self):
        response = self.upload({}, content=b"data")
        self.assertEqual(401, response.status_code)
        self.assertFalse((self.settings.accounts_dir / "everyday").exists())


if __name__ == "__main__":
    unittest.main()
