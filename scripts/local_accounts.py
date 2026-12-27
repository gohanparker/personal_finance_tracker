from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


logger = logging.getLogger("finance-local-accounts")

ACCOUNT_FILE_NAME = "account.json"
ACCOUNT_FILE_VERSION = 1
PBKDF2_ITERATIONS = 200_000
PIN_SALT_BYTES = 16
USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
PIN_PATTERN = re.compile(r"^[0-9]{4,12}$")
SALT_HEX_PATTERN = re.compile(r"^[0-9a-f]{32}$")
HASH_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MIN_ITERATIONS = 1_000
MAX_ITERATIONS = 10_000_000

USERNAME_HINT = (
    "Username must be 3 to 32 characters using letters, numbers, dots, dashes or "
    "underscores, starting with a letter or number."
)
PIN_HINT = "PIN must be 4 to 12 digits."


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _derive_pin(pin: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, iterations)


class AccountError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class AccountExistsError(AccountError):
    def __init__(
        self,
        message: str = "An account already exists on this desktop. Log in instead.",
    ):
        super().__init__("account_exists", message, 409)


def normalize_username(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AccountError("invalid_username", USERNAME_HINT, 400)
    username = raw.strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise AccountError("invalid_username", USERNAME_HINT, 400)
    return username


def validate_pin(raw: Any) -> str:
    if not isinstance(raw, str):
        raise AccountError("invalid_pin", PIN_HINT, 400)
    pin = raw.strip()
    if not PIN_PATTERN.fullmatch(pin):
        raise AccountError("invalid_pin", PIN_HINT, 400)
    return pin


@dataclass(frozen=True)
class Account:
    username: str
    pin_salt: str
    pin_hash: str
    pin_iterations: int
    created_at: str
    updated_at: str

    @property
    def fingerprint(self) -> str:
        material = (
            f"finance-account-v1:{self.username}:{self.pin_salt}:"
            f"{self.pin_hash}:{self.pin_iterations}"
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _account_from_payload(payload: Any) -> Account | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("version") != ACCOUNT_FILE_VERSION:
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
    created_at = payload.get("created_at")
    updated_at = payload.get("updated_at")
    return Account(
        username=username,
        pin_salt=pin_salt,
        pin_hash=pin_hash,
        pin_iterations=iterations,
        created_at=created_at if isinstance(created_at, str) else "",
        updated_at=updated_at if isinstance(updated_at, str) else "",
    )


class AccountStore:
    """One local username + PIN account stored in ``<data_dir>/account.json``.

    The store reads the file on every call so the desktop dashboard and the phone
    API (separate processes) always agree on the current account and fingerprint.
    """

    def __init__(self, data_dir: Path, *, iterations: int = PBKDF2_ITERATIONS):
        if not isinstance(iterations, int) or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
            raise ValueError("iterations must be between 1,000 and 10,000,000")
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / ACCOUNT_FILE_NAME
        self.iterations = iterations

    def load(self) -> Account | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("Could not read account file %s (%s)", self.path, exc)
            return None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("Ignoring invalid account file %s (%s)", self.path, exc)
            return None
        account = _account_from_payload(payload)
        if account is None:
            logger.warning("Ignoring malformed account file %s", self.path)
        return account

    def is_configured(self) -> bool:
        return self.load() is not None

    def fingerprint(self) -> str:
        account = self.load()
        return account.fingerprint if account is not None else ""

    def create(self, raw_username: Any, raw_pin: Any) -> Account:
        if self.load() is not None:
            raise AccountExistsError()
        username = normalize_username(raw_username)
        pin = validate_pin(raw_pin)
        salt = secrets.token_bytes(PIN_SALT_BYTES)
        derived = _derive_pin(pin, salt, self.iterations)
        now = _now_iso()
        account = Account(
            username=username,
            pin_salt=salt.hex(),
            pin_hash=derived.hex(),
            pin_iterations=self.iterations,
            created_at=now,
            updated_at=now,
        )
        payload = {
            "version": ACCOUNT_FILE_VERSION,
            "username": account.username,
            "pin_salt": account.pin_salt,
            "pin_hash": account.pin_hash,
            "pin_iterations": account.pin_iterations,
            "created_at": account.created_at,
            "updated_at": account.updated_at,
        }
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_name(f".{self.path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        logger.info("Created local account %s in %s", account.username, self.path)
        return account

    def authenticate(self, raw_username: Any, raw_pin: Any) -> bool:
        if not isinstance(raw_username, str) or not isinstance(raw_pin, str):
            return False
        username = raw_username.strip().lower()
        pin = raw_pin.strip()
        if len(username) > 128 or len(pin) > 128:
            return False
        account = self.load()
        if account is None:
            return False
        derived = _derive_pin(pin, bytes.fromhex(account.pin_salt), account.pin_iterations)
        username_ok = hmac.compare_digest(
            account.username.encode("utf-8"), username.encode("utf-8")
        )
        pin_ok = hmac.compare_digest(derived, bytes.fromhex(account.pin_hash))
        return bool(username_ok and pin_ok)
