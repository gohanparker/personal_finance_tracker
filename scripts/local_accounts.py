from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from scripts.database_lock import DatabaseBusyError, open_database


logger = logging.getLogger("finance-local-accounts")

ACCOUNT_FILE_NAME = "account.json"  # legacy migration source only
ACCOUNT_FILE_VERSION = 1
PBKDF2_ITERATIONS = 200_000
PASSWORD_SALT_BYTES = 16
USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
SALT_HEX_PATTERN = re.compile(r"^[0-9a-f]{32}$")
HASH_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MIN_ITERATIONS = 1_000
MAX_ITERATIONS = 10_000_000

USERNAME_HINT = (
    "Username must be 3 to 32 characters using letters, numbers, dots, dashes or "
    "underscores, starting with a letter or number."
)
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
PASSWORD_HINT = f"Password must be {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters."


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _derive_password(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


class AccountError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class AccountExistsError(AccountError):
    def __init__(
        self,
        message: str = "An account already exists for this finance database. Log in instead.",
    ):
        super().__init__("account_exists", message, 409)


def normalize_username(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AccountError("invalid_username", USERNAME_HINT, 400)
    username = raw.strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise AccountError("invalid_username", USERNAME_HINT, 400)
    return username


def validate_password(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AccountError("invalid_password", PASSWORD_HINT, 400)
    password = raw
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise AccountError("invalid_password", PASSWORD_HINT, 400)
    return password


@dataclass(frozen=True)
class Account:
    user_id: str
    username: str
    password_salt: str
    password_hash: str
    password_iterations: int
    created_at: str
    updated_at: str
    household_id: str = "home"

    @property
    def fingerprint(self) -> str:
        material = (
            f"finance-account-v2:{self.user_id}:{self.username}:{self.password_salt}:"
            f"{self.password_hash}:{self.password_iterations}:{self.household_id}"
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _legacy_account_from_payload(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or payload.get("version") != ACCOUNT_FILE_VERSION:
        return None
    username = payload.get("username")
    pin_salt = payload.get("pin_salt")
    pin_hash = payload.get("pin_hash")
    iterations = payload.get("pin_iterations")
    if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username):
        return None
    if not isinstance(pin_salt, str) or not SALT_HEX_PATTERN.fullmatch(pin_salt):
        return None
    if not isinstance(pin_hash, str) or not HASH_HEX_PATTERN.fullmatch(pin_hash):
        return None
    if (
        not isinstance(iterations, int)
        or isinstance(iterations, bool)
        or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS
    ):
        return None
    return {
        "username": username,
        "pin_salt": pin_salt,
        "pin_hash": pin_hash,
        "pin_iterations": iterations,
        "created_at": payload.get("created_at") or _now_iso(),
        "updated_at": payload.get("updated_at") or _now_iso(),
    }


def _account_from_row(row: tuple[Any, ...]) -> Account:
    return Account(
        user_id=str(row[0]),
        username=str(row[1]),
        password_salt=str(row[2]),
        password_hash=str(row[3]),
        password_iterations=int(row[4]),
        created_at=str(row[5]),
        updated_at=str(row[6]),
        household_id=str(row[7]),
    )


class AccountStore:
    """User and mobile-session records stored in the synchronized DuckDB file.

    ``account.json`` is read once as a migration source for installations made
    before accounts were moved into the shared database. New account records and
    session rows travel with every successful database sync.
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        database_path: Path | None = None,
        iterations: int = PBKDF2_ITERATIONS,
    ):
        if not isinstance(iterations, int) or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
            raise ValueError("iterations must be between 1,000 and 10,000,000")
        self.data_dir = Path(data_dir)
        self.path = Path(database_path) if database_path is not None else self.data_dir / "finance.duckdb"
        self.legacy_path = self.data_dir / ACCOUNT_FILE_NAME
        self.iterations = iterations

    @staticmethod
    def _ensure_schema(connection: duckdb.DuckDBPyConnection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_users (
              user_id VARCHAR PRIMARY KEY,
              username VARCHAR NOT NULL,
              username_key VARCHAR NOT NULL UNIQUE,
              password_salt VARCHAR NOT NULL,
              password_hash VARCHAR NOT NULL,
              password_iterations INTEGER NOT NULL,
              household_id VARCHAR NOT NULL,
              created_at VARCHAR NOT NULL,
              updated_at VARCHAR NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_sessions (
              token_sha256 VARCHAR PRIMARY KEY,
              user_id VARCHAR NOT NULL,
              account_fingerprint VARCHAR NOT NULL,
              expires_at DOUBLE NOT NULL,
              created_at VARCHAR NOT NULL
            )
            """
        )

    def _migrate_legacy_locked(self, connection: duckdb.DuckDBPyConnection) -> None:
        count = connection.execute("SELECT COUNT(*) FROM app_users").fetchone()[0]
        if count:
            return
        try:
            payload = json.loads(self.legacy_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("Could not migrate legacy account file %s (%s)", self.legacy_path, exc)
            return
        legacy = _legacy_account_from_payload(payload)
        if legacy is None:
            logger.warning("Ignoring malformed legacy account file %s", self.legacy_path)
            return
        user_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO app_users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                user_id,
                legacy["username"],
                legacy["username"].lower(),
                legacy["pin_salt"],
                legacy["pin_hash"],
                legacy["pin_iterations"],
                "home",
                legacy["created_at"],
                legacy["updated_at"],
            ],
        )
        logger.info("Migrated legacy account %s into %s", legacy["username"], self.path)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return open_database(self.path)

    def _has_valid_legacy_account_file(self) -> bool:
        try:
            payload = json.loads(self.legacy_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return False
        return _legacy_account_from_payload(payload) is not None

    def load(self, raw_username: Any | None = None) -> Account | None:
        if raw_username is not None and not isinstance(raw_username, str):
            return None
        if not self.path.is_file() and not self._has_valid_legacy_account_file():
            # Read-only callers (dashboard auth gate, API ping, login checks)
            # must not create an empty local database while the shared copy is
            # offline. An actual migration below is the only read that writes.
            return None
        try:
            with self._connect() as connection:
                self._ensure_schema(connection)
                self._migrate_legacy_locked(connection)
                if raw_username is None:
                    row = connection.execute(
                        """
                        SELECT user_id, username, password_salt, password_hash, password_iterations,
                               created_at, updated_at, household_id
                        FROM app_users ORDER BY created_at, user_id LIMIT 1
                        """
                    ).fetchone()
                else:
                    row = connection.execute(
                        """
                        SELECT user_id, username, password_salt, password_hash, password_iterations,
                               created_at, updated_at, household_id
                        FROM app_users WHERE username_key = ? LIMIT 1
                        """,
                        [raw_username.strip().lower()],
                    ).fetchone()
        except (OSError, duckdb.Error, DatabaseBusyError) as exc:
            logger.warning("Could not read account database %s (%s)", self.path, exc)
            return None
        return _account_from_row(row) if row else None

    def is_configured(self) -> bool:
        return self.load() is not None

    def fingerprint(self) -> str:
        account = self.load()
        return account.fingerprint if account is not None else ""

    def create(self, raw_username: Any, raw_password: Any) -> Account:
        username = normalize_username(raw_username)
        password = validate_password(raw_password)
        salt = secrets.token_bytes(PASSWORD_SALT_BYTES)
        derived = _derive_password(password, salt, self.iterations)
        now = _now_iso()
        account = Account(
            user_id=str(uuid.uuid4()),
            username=username,
            password_salt=salt.hex(),
            password_hash=derived.hex(),
            password_iterations=self.iterations,
            created_at=now,
            updated_at=now,
        )
        with self._connect() as connection:
            self._ensure_schema(connection)
            self._migrate_legacy_locked(connection)
            if connection.execute("SELECT 1 FROM app_users LIMIT 1").fetchone():
                raise AccountExistsError()
            try:
                connection.execute(
                    "INSERT INTO app_users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        account.user_id,
                        account.username,
                        account.username,
                        account.password_salt,
                        account.password_hash,
                        account.password_iterations,
                        account.household_id,
                        account.created_at,
                        account.updated_at,
                    ],
                )
            except duckdb.ConstraintException as exc:
                raise AccountExistsError() from exc
        logger.info("Created shared-database account %s in %s", account.username, self.path)
        return account

    def authenticate(self, raw_username: Any, raw_password: Any) -> bool:
        if not isinstance(raw_username, str) or not isinstance(raw_password, str):
            return False
        username = raw_username.strip().lower()
        password = raw_password
        if len(username) > 128 or len(password) > PASSWORD_MAX_LENGTH:
            return False
        account = self.load(username)
        if account is None:
            return False
        derived = _derive_password(
            password,
            bytes.fromhex(account.password_salt),
            account.password_iterations,
        )
        username_ok = hmac.compare_digest(account.username.encode("utf-8"), username.encode("utf-8"))
        password_ok = hmac.compare_digest(derived, bytes.fromhex(account.password_hash))
        return bool(username_ok and password_ok)

    def change_password(self, raw_username: Any, old_password: Any, new_password: Any) -> Account:
        if not self.authenticate(raw_username, old_password):
            raise AccountError("invalid_credentials", "Current password is incorrect.", 401)
        username = normalize_username(raw_username)
        password = validate_password(new_password)
        salt = secrets.token_bytes(PASSWORD_SALT_BYTES)
        derived = _derive_password(password, salt, self.iterations)
        now = _now_iso()
        with self._connect() as connection:
            self._ensure_schema(connection)
            row = connection.execute(
                "SELECT user_id, created_at, household_id FROM app_users WHERE username_key = ?",
                [username],
            ).fetchone()
            if row is None:
                raise AccountError("account_not_found", "Account was not found.", 404)
            user_id, created_at, household_id = row
            connection.execute(
                """
                UPDATE app_users
                SET password_salt = ?, password_hash = ?, password_iterations = ?, updated_at = ?
                WHERE user_id = ?
                """,
                [salt.hex(), derived.hex(), self.iterations, now, user_id],
            )
            connection.execute("DELETE FROM app_sessions WHERE user_id = ?", [user_id])
        updated = self.load(username)
        if updated is None:
            raise AccountError("account_not_found", "Account was not found.", 404)
        return updated

    def save_session(self, token_hash: str, account: Account, expires_at: float) -> None:
        with self._connect() as connection:
            self._ensure_schema(connection)
            connection.execute(
                "INSERT OR REPLACE INTO app_sessions VALUES (?, ?, ?, ?, ?)",
                [token_hash, account.user_id, account.fingerprint, expires_at, _now_iso()],
            )

    def session_is_valid(self, token_hash: str, now: float) -> bool:
        if not self.path.is_file():
            return False
        try:
            with self._connect() as connection:
                self._ensure_schema(connection)
                row = connection.execute(
                    """
                    SELECT s.expires_at, s.account_fingerprint, u.user_id, u.username,
                           u.password_salt, u.password_hash, u.password_iterations, u.created_at,
                           u.updated_at, u.household_id
                    FROM app_sessions s JOIN app_users u ON u.user_id = s.user_id
                    WHERE s.token_sha256 = ? LIMIT 1
                    """,
                    [token_hash],
                ).fetchone()
                if row is None:
                    return False
                expires_at, fingerprint, user_id, username, salt, password_hash, iterations, created, updated, household = row
                if float(expires_at) <= now:
                    connection.execute("DELETE FROM app_sessions WHERE token_sha256 = ?", [token_hash])
                    return False
                account = Account(str(user_id), str(username), str(salt), str(password_hash), int(iterations), str(created), str(updated), str(household))
                return account.fingerprint == fingerprint
        except (OSError, duckdb.Error, DatabaseBusyError) as exc:
            logger.warning("Could not validate account session in %s (%s)", self.path, exc)
            return False

    def revoke_session(self, token_hash: str) -> None:
        with self._connect() as connection:
            self._ensure_schema(connection)
            connection.execute("DELETE FROM app_sessions WHERE token_sha256 = ?", [token_hash])
