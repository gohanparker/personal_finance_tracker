from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from pathlib import Path
from typing import Any, Callable

import duckdb
from flask import Flask, Response, g, jsonify, request

from scripts.local_ingestion import ACCOUNTS_DIR_NAME, ensure_accounts_directory


logger = logging.getLogger("finance-mobile-api")

API_VERSION = 1
ACCESS_FILE_NAME = "mobile_access.json"
SESSIONS_FILE_NAME = "mobile_sessions.json"
PIN_PATTERN = re.compile(r"^[0-9]{4,12}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
WHITESPACE_PATTERN = re.compile(r"\s+")
DATE_MIN = date(1970, 1, 1)
DATE_MAX = date(2100, 12, 31)
MAX_AMOUNT = Decimal("1000000000")
ACCOUNT_SLUG_MAX = 40
CATEGORY_SLUG_MAX = 60
ALLOWED_UPLOAD_EXTENSIONS = (".csv", ".pdf")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _utc_now().isoformat()


def slugify(value: str, max_length: int = ACCOUNT_SLUG_MAX) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return slug[:max_length].strip("_")


# ---------------------------------------------------------------------------
# PIN + access file
# ---------------------------------------------------------------------------


def resolve_pin(
    data_dir: Path,
    explicit_pin: str | None = None,
    env_pin: str | None = None,
) -> str:
    for source, candidate in (("--pin", explicit_pin), ("FINANCE_APP_PIN", env_pin)):
        if candidate is not None and candidate.strip() != "":
            pin = candidate.strip()
            if not PIN_PATTERN.fullmatch(pin):
                raise ValueError(f"{source} must contain 4 to 12 digits")
            return pin
    return _load_or_create_access_pin(data_dir)


def _load_or_create_access_pin(data_dir: Path) -> str:
    path = data_dir / ACCESS_FILE_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        payload = None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s (%s); generating a new PIN", path, exc)
        payload = None
    if isinstance(payload, dict):
        existing = payload.get("pin")
        if isinstance(existing, str) and PIN_PATTERN.fullmatch(existing):
            return existing

    pin = f"{secrets.randbelow(1_000_000):06d}"
    data_dir.mkdir(parents=True, exist_ok=True)
    access = {
        "pin": pin,
        "created_at": _now_iso(),
        "note": "PIN for the Personal Finance Android app. Keep this file private.",
    }
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text(json.dumps(access, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, path)
    logger.info("Generated a new app PIN in %s", path)
    return pin


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class AuthManager:
    pin: str
    token_ttl_seconds: int = 30 * 24 * 3600
    max_failures: int = 8
    failure_window_seconds: int = 300
    sessions_path: Path | None = None
    _tokens: dict[str, float] = field(default_factory=dict)
    _failures: dict[str, deque[float]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _pin_bytes: bytes = field(init=False)

    def __post_init__(self) -> None:
        self._pin_bytes = self.pin.encode("utf-8")
        self._load_sessions()

    def _pin_fingerprint(self) -> str:
        return hashlib.sha256(f"finance-app-pin:{self.pin}".encode("utf-8")).hexdigest()

    def _load_sessions(self) -> None:
        if self.sessions_path is None:
            return
        try:
            payload = json.loads(self.sessions_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(
                "Could not read saved sessions from %s (%s); starting with none",
                self.sessions_path,
                exc,
            )
            return
        if not isinstance(payload, dict):
            return
        if payload.get("pin_fingerprint") != self._pin_fingerprint():
            logger.info("Ignoring saved sessions because the app PIN changed")
            return
        sessions = payload.get("sessions")
        if not isinstance(sessions, list):
            return
        now = time.time()
        loaded = 0
        for entry in sessions:
            if not isinstance(entry, dict):
                continue
            token_hash = entry.get("token_sha256")
            expires_at = entry.get("expires_at")
            if not isinstance(token_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", token_hash):
                continue
            if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
                continue
            if expires_at <= now:
                continue
            self._tokens[token_hash] = float(expires_at)
            loaded += 1
        if loaded:
            logger.info("Loaded %d saved app session(s) from %s", loaded, self.sessions_path)

    def _save_sessions_locked(self, now: float) -> None:
        if self.sessions_path is None:
            return
        self._tokens = {key: expiry for key, expiry in self._tokens.items() if expiry > now}
        payload = {
            "version": 1,
            "pin_fingerprint": self._pin_fingerprint(),
            "sessions": [
                {"token_sha256": key, "expires_at": expiry}
                for key, expiry in sorted(self._tokens.items(), key=lambda item: item[1])
            ],
        }
        try:
            self.sessions_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.sessions_path.with_name(f".{self.sessions_path.name}.tmp")
            tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.sessions_path)
        except OSError:
            logger.exception("Could not save app sessions to %s", self.sessions_path)

    def verify_pin(self, candidate: str) -> bool:
        return hmac.compare_digest(candidate.encode("utf-8"), self._pin_bytes)

    def _prune_failures(self, client: str, now: float) -> deque[float]:
        failures = self._failures.setdefault(client, deque())
        cutoff = now - self.failure_window_seconds
        while failures and failures[0] <= cutoff:
            failures.popleft()
        if not failures:
            self._failures.pop(client, None)
            failures = deque()
        return failures

    def rate_limit(self, client: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            failures = self._prune_failures(client, now)
            if len(failures) < self.max_failures:
                return False, 0
            retry_after = max(1, math.ceil(self.failure_window_seconds - (now - failures[0])))
            return True, retry_after

    def record_failure(self, client: str) -> None:
        now = time.monotonic()
        with self._lock:
            failures = self._prune_failures(client, now)
            failures.append(now)
            self._failures[client] = failures

    def clear_failures(self, client: str) -> None:
        with self._lock:
            self._failures.pop(client, None)

    def issue_token(self) -> tuple[str, datetime]:
        token = secrets.token_urlsafe(32)
        expires_at = _utc_now() + timedelta(seconds=self.token_ttl_seconds)
        now = time.time()
        with self._lock:
            self._tokens[_hash_token(token)] = expires_at.timestamp()
            self._save_sessions_locked(now)
        return token, expires_at

    def validate_token(self, token: str) -> bool:
        token_hash = _hash_token(token)
        now = time.time()
        with self._lock:
            expires_at = self._tokens.get(token_hash)
            if expires_at is None:
                return False
            if expires_at <= now:
                self._tokens.pop(token_hash, None)
                self._save_sessions_locked(now)
                return False
            return True

    def revoke_token(self, token: str) -> None:
        token_hash = _hash_token(token)
        with self._lock:
            if self._tokens.pop(token_hash, None) is not None:
                self._save_sessions_locked(time.time())


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


class ValidationError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _json_error(code: str, message: str, status: int) -> tuple[Response, int]:
    return jsonify({"error": code, "message": message}), status


def _coerce_amount(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValidationError("invalid_amount", "Enter an amount greater than 0.")
    if not isinstance(value, (int, float, str)):
        raise ValidationError("invalid_amount", "Enter an amount greater than 0.")
    text = str(value).strip()
    if not text:
        raise ValidationError("invalid_amount", "Enter an amount greater than 0.")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValidationError("invalid_amount", "Enter an amount greater than 0.") from exc
    if not amount.is_finite() or amount <= 0 or amount > MAX_AMOUNT:
        raise ValidationError(
            "invalid_amount", "Amount must be greater than 0 and at most 1,000,000,000."
        )
    rounded = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded <= 0:
        raise ValidationError("invalid_amount", "Amount must be at least 0.01.")
    return rounded


def _parse_transaction_payload(
    payload: Any, household_id: str, default_currency: str
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("invalid_request", "Send a JSON object describing the transaction.")

    raw_transaction_id = payload.get("transaction_id")
    transaction_id: str | None = None
    if raw_transaction_id is not None:
        if not isinstance(raw_transaction_id, str) or not raw_transaction_id.strip():
            raise ValidationError("invalid_transaction_id", "transaction_id must be a UUID.")
        try:
            transaction_id = str(uuid.UUID(raw_transaction_id.strip()))
        except ValueError as exc:
            raise ValidationError(
                "invalid_transaction_id", "transaction_id must be a UUID."
            ) from exc

    raw_date = payload.get("date")
    if not isinstance(raw_date, str) or not DATE_PATTERN.fullmatch(raw_date.strip()):
        raise ValidationError("invalid_date", "Choose a valid date (YYYY-MM-DD).")
    try:
        transaction_date = date.fromisoformat(raw_date.strip())
    except ValueError as exc:
        raise ValidationError("invalid_date", "Choose a valid date (YYYY-MM-DD).") from exc
    if not DATE_MIN <= transaction_date <= DATE_MAX:
        raise ValidationError("invalid_date", "Date is outside the supported range.")

    description = payload.get("description")
    if not isinstance(description, str):
        raise ValidationError("invalid_description", "Enter a description.")
    description = WHITESPACE_PATTERN.sub(" ", description).strip()
    if not description:
        raise ValidationError("invalid_description", "Enter a description.")
    if len(description) > 200:
        raise ValidationError("invalid_description", "Keep the description under 200 characters.")

    account_raw = payload.get("account")
    if not isinstance(account_raw, str):
        raise ValidationError("invalid_account", "Choose an account.")
    account_id = slugify(account_raw)
    if not account_id:
        raise ValidationError(
            "invalid_account", "Account needs at least one letter or number."
        )

    transaction_type = payload.get("type")
    if transaction_type not in ("expense", "income"):
        raise ValidationError("invalid_type", "Type must be 'expense' or 'income'.")

    amount = _coerce_amount(payload.get("amount"))

    raw_currency = payload.get("currency")
    if raw_currency is None or (isinstance(raw_currency, str) and not raw_currency.strip()):
        currency = default_currency
    elif isinstance(raw_currency, str):
        currency = raw_currency.strip().upper()
    else:
        raise ValidationError("invalid_currency", "Currency must be a three-letter code.")
    if not CURRENCY_PATTERN.fullmatch(currency):
        raise ValidationError("invalid_currency", "Currency must be a three-letter code.")

    raw_category = payload.get("category")
    category_input: str | None = None
    if raw_category is not None:
        if not isinstance(raw_category, str):
            raise ValidationError("invalid_category", "Category must be text.")
        if raw_category.strip():
            category_input = slugify(raw_category, CATEGORY_SLUG_MAX)
            if not category_input:
                raise ValidationError(
                    "invalid_category", "Category needs at least one letter or number."
                )

    raw_counterparty = payload.get("counterparty")
    counterparty: str | None = None
    if raw_counterparty is not None:
        if not isinstance(raw_counterparty, str):
            raise ValidationError("invalid_counterparty", "Counterparty must be text.")
        counterparty = WHITESPACE_PATTERN.sub(" ", raw_counterparty).strip() or None
        if counterparty and len(counterparty) > 120:
            raise ValidationError(
                "invalid_counterparty", "Keep the counterparty under 120 characters."
            )

    return {
        "transaction_id": transaction_id,
        "transaction_date": transaction_date.isoformat(),
        "description": description,
        "account_id": account_id,
        "transaction_type": transaction_type,
        "amount": amount,
        "currency": currency,
        "category_input": category_input,
        "counterparty": counterparty,
    }


def _sanitize_upload_filename(raw_name: str) -> str:
    name = raw_name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    if not name:
        return ""
    stem, suffix = os.path.splitext(name)
    suffix = suffix.lower()
    stem = stem.strip("._")[:100] or "statement"
    return f"{stem}{suffix}"


def _unique_destination(directory: Path, file_name: str) -> Path:
    stem, suffix = os.path.splitext(file_name)
    candidate = directory / file_name
    counter = 1
    while candidate.exists():
        candidate = directory / f"{stem}_{counter}{suffix}"
        counter += 1
    return candidate


def _move_with_retry(source: Path, destination: Path) -> None:
    last_error: OSError | None = None
    for attempt in range(6):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.1 * (attempt + 1))
    raise last_error or PermissionError("Could not move the uploaded file into the accounts folder")


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


def _account_folders(accounts_dir: Path) -> list[str]:
    if not accounts_dir.is_dir():
        return []
    accounts: set[str] = set()
    for entry in accounts_dir.iterdir():
        if entry.is_dir() and not entry.name.startswith("."):
            slug = slugify(entry.name)
            if slug:
                accounts.add(slug)
    return sorted(accounts)


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _build_snapshot(data_dir: Path, household_id: str, default_currency: str) -> dict[str, Any]:
    account_folders = _account_folders(data_dir / ACCOUNTS_DIR_NAME)
    database_path = data_dir / "finance.duckdb"
    snapshot: dict[str, Any] = {
        "api_version": API_VERSION,
        "server_time": _now_iso(),
        "household_id": household_id,
        "default_currency": default_currency,
        "initialized": False,
        "accounts": account_folders,
        "currencies": [default_currency],
        "transactions": [],
        "imports": [],
    }
    if not database_path.exists():
        return snapshot

    connection = duckdb.connect(str(database_path), read_only=True)
    try:
        account_rows = connection.execute(
            """
            SELECT DISTINCT account_id FROM v_transactions
            WHERE household_id = ? ORDER BY account_id
            """,
            [household_id],
        ).fetchall()
        currency_rows = connection.execute(
            """
            SELECT DISTINCT currency FROM v_transactions
            WHERE household_id = ? ORDER BY currency
            """,
            [household_id],
        ).fetchall()
        transaction_rows = connection.execute(
            """
            SELECT transaction_id, account_id, transaction_date, description, counterparty,
                   category_id, transaction_type, amount, signed_amount, currency,
                   status, source_system, loaded_at
            FROM v_transactions
            WHERE household_id = ?
            ORDER BY transaction_date DESC, loaded_at DESC, transaction_id
            """,
            [household_id],
        ).fetchall()
        try:
            import_rows = connection.execute(
                """
                SELECT file_name, status, parser, transaction_count, error_message, synced_at
                FROM inbox_files
                WHERE household_id = ?
                ORDER BY synced_at DESC
                LIMIT 15
                """,
                [household_id],
            ).fetchall()
        except duckdb.Error:
            import_rows = []
    finally:
        connection.close()

    import_columns = (
        "file_name", "status", "parser", "transaction_count", "error_message", "synced_at",
    )
    transaction_keys = (
        "transaction_id", "account_id", "transaction_date", "description", "counterparty",
        "category_id", "transaction_type", "amount", "signed_amount", "currency", "status",
        "source_system", "loaded_at",
    )
    accounts = sorted(set(account_folders) | {row[0] for row in account_rows})
    currencies = [row[0] for row in currency_rows] or [default_currency]
    if default_currency not in currencies:
        currencies = sorted(set(currencies) | {default_currency})

    snapshot.update(
        {
            "initialized": True,
            "accounts": accounts,
            "currencies": currencies,
            "transactions": [
                {key: _json_safe(value) for key, value in zip(transaction_keys, row)}
                for row in transaction_rows
            ],
            "imports": [
                {key: _json_safe(value) for key, value in zip(import_columns, row)}
                for row in import_rows
            ],
        }
    )
    return snapshot


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(
    data_dir: Path,
    *,
    pin: str | None = None,
    env_pin: str | None = None,
    household_id: str = "home",
    default_currency: str = "AUD",
    max_upload_mb: int = 25,
    token_ttl_seconds: int = 30 * 24 * 3600,
    max_login_failures: int = 8,
    login_failure_window_seconds: int = 300,
) -> Flask:
    data_dir = Path(data_dir).resolve()
    household_id = household_id.strip().lower()
    default_currency = default_currency.strip().upper()
    if not household_id:
        raise ValueError("household_id must not be empty")
    if not CURRENCY_PATTERN.fullmatch(default_currency):
        raise ValueError("default_currency must be a three-letter code")
    if max_upload_mb < 1:
        raise ValueError("max_upload_mb must be at least 1")

    if pin is not None:
        pin = pin.strip()
        if not PIN_PATTERN.fullmatch(pin):
            raise ValueError("pin must contain 4 to 12 digits")
        effective_pin = pin
    else:
        effective_pin = resolve_pin(data_dir, env_pin=env_pin)

    accounts_dir = ensure_accounts_directory(data_dir)
    manual_entries_dir = data_dir / "manual_entries"
    upload_tmp_dir = data_dir / ".upload_tmp"
    for directory in (data_dir, accounts_dir, manual_entries_dir, upload_tmp_dir):
        directory.mkdir(parents=True, exist_ok=True)
    for stale in upload_tmp_dir.glob("upload-*"):
        try:
            stale.unlink()
        except OSError:
            pass

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = (max_upload_mb + 2) * 1024 * 1024
    app.config["JSON_SORT_KEYS"] = False
    auth = AuthManager(
        pin=effective_pin,
        token_ttl_seconds=token_ttl_seconds,
        max_failures=max_login_failures,
        failure_window_seconds=login_failure_window_seconds,
        sessions_path=data_dir / SESSIONS_FILE_NAME,
    )
    upload_lock = threading.Lock()
    app.extensions["finance_auth"] = auth
    app.extensions["finance_upload_lock"] = upload_lock

    def require_auth(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            header = request.headers.get("Authorization", "")
            scheme, _, token = header.partition(" ")
            token = token.strip()
            if scheme.lower() != "bearer" or not token or not auth.validate_token(token):
                return _json_error(
                    "unauthorized", "Your session is missing or expired. Sign in again.", 401
                )
            g.auth_token = token
            return view(*args, **kwargs)

        return wrapped

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
        )
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(413)
    def handle_too_large(_error: Any) -> tuple[Response, int]:
        return _json_error(
            "file_too_large", f"File exceeds the {max_upload_mb} MB limit.", 413
        )

    @app.errorhandler(404)
    def handle_not_found(_error: Any) -> tuple[Response, int]:
        return _json_error("not_found", "Unknown API endpoint.", 404)

    @app.errorhandler(405)
    def handle_method_not_allowed(_error: Any) -> tuple[Response, int]:
        return _json_error("method_not_allowed", "Method not allowed for this endpoint.", 405)

    @app.get("/api/ping")
    def ping() -> Response:
        return jsonify(
            {
                "service": "personal-finance-tracker",
                "api_version": API_VERSION,
                "server_time": _now_iso(),
            }
        )

    @app.post("/api/login")
    def login() -> Any:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _json_error("invalid_request", "Send a JSON body with your PIN.", 400)
        candidate = payload.get("pin")
        if not isinstance(candidate, str) or not candidate.strip():
            return _json_error("pin_required", "Enter your PIN.", 400)
        client = request.remote_addr or "unknown"
        limited, retry_after = auth.rate_limit(client)
        if limited:
            response, status = _json_error(
                "rate_limited", "Too many incorrect attempts. Try again shortly.", 429
            )
            response.headers["Retry-After"] = str(retry_after)
            return response, status
        if not auth.verify_pin(candidate.strip()):
            auth.record_failure(client)
            return _json_error("invalid_pin", "Incorrect PIN.", 401)
        auth.clear_failures(client)
        token, expires_at = auth.issue_token()
        return jsonify(
            {
                "token": token,
                "expires_at": expires_at.isoformat(),
                "server_time": _now_iso(),
                "household_id": household_id,
                "default_currency": default_currency,
                "api_version": API_VERSION,
            }
        )

    @app.post("/api/logout")
    @require_auth
    def logout() -> Response:
        auth.revoke_token(g.auth_token)
        return jsonify({"status": "ok"})

    @app.get("/api/sync")
    @require_auth
    def sync() -> Any:
        try:
            return jsonify(_build_snapshot(data_dir, household_id, default_currency))
        except duckdb.Error:
            logger.exception("Could not read the finance database")
            return _json_error(
                "database_busy",
                "The desktop tracker is busy updating its database. Try again in a moment.",
                503,
            )

    @app.post("/api/transactions")
    @require_auth
    def queue_transaction() -> Any:
        try:
            entry = _parse_transaction_payload(
                request.get_json(silent=True), household_id, default_currency
            )
        except ValidationError as exc:
            return _json_error(exc.code, exc.message, exc.status)

        transaction_id = entry["transaction_id"] or str(uuid.uuid4())
        amount: Decimal = entry["amount"]
        record = {
            "version": 1,
            "transaction_id": transaction_id,
            "household_id": household_id,
            "account_id": entry["account_id"],
            "transaction_date": entry["transaction_date"],
            "description": entry["description"],
            "counterparty": entry["counterparty"],
            "category_input": entry["category_input"],
            "transaction_type": entry["transaction_type"],
            "amount": f"{amount:.2f}",
            "currency": entry["currency"],
            "created_at": _now_iso(),
        }
        try:
            manual_entries_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = manual_entries_dir / f".{transaction_id}.json.tmp"
            tmp_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_path, manual_entries_dir / f"{transaction_id}.json")
        except OSError:
            logger.exception("Could not queue manual transaction")
            return _json_error(
                "storage_error", "Could not save the transaction on the desktop. Try again.", 500
            )

        return (
            jsonify(
                {
                    "status": "queued",
                    "transaction_id": transaction_id,
                    "account_id": entry["account_id"],
                    "amount": f"{amount:.2f}",
                    "currency": entry["currency"],
                    "message": "Saved for the watcher. It will appear on the dashboard within about 10 seconds.",
                }
            ),
            202,
        )

    @app.post("/api/upload")
    @require_auth
    def upload_statement() -> Any:
        account_id = slugify(request.form.get("account", ""))
        if not account_id:
            return _json_error(
                "invalid_account", "Choose an account with at least one letter or number.", 400
            )

        uploaded = request.files.get("file")
        if uploaded is None or not uploaded.filename:
            return _json_error("file_required", "Attach a CSV or PDF statement.", 400)
        safe_name = _sanitize_upload_filename(uploaded.filename)
        if not safe_name or os.path.splitext(safe_name)[1].lower() not in ALLOWED_UPLOAD_EXTENSIONS:
            return _json_error(
                "unsupported_file_type", "Only CSV and PDF statements are supported.", 400
            )

        extension = os.path.splitext(safe_name)[1].lower()
        max_bytes = max_upload_mb * 1024 * 1024
        tmp_path: Path | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix="upload-", suffix=extension, dir=str(upload_tmp_dir)
            )
            tmp_path = Path(tmp_name)
            size = 0
            with os.fdopen(fd, "wb") as handle:
                while True:
                    chunk = uploaded.stream.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValidationError(
                            "file_too_large",
                            f"File exceeds the {max_upload_mb} MB limit.",
                            413,
                        )
                    handle.write(chunk)
            if size == 0:
                raise ValidationError("file_empty", "The uploaded file is empty.", 400)

            destination_dir = accounts_dir / account_id
            destination_dir.mkdir(parents=True, exist_ok=True)
            with upload_lock:
                destination = _unique_destination(destination_dir, safe_name)
                _move_with_retry(tmp_path, destination)
            tmp_path = None
        except ValidationError as exc:
            return _json_error(exc.code, exc.message, exc.status)
        except OSError:
            logger.exception("Could not store uploaded statement")
            return _json_error(
                "storage_error", "Could not save the statement into the accounts folder. Try again.", 500
            )
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

        relative_name = f"{account_id}/{destination.name}"
        return (
            jsonify(
                {
                    "status": "queued",
                    "account_id": account_id,
                    "file_name": relative_name,
                    "size_bytes": size,
                    "message": f"Saved {relative_name} to the accounts folder. The watcher will import it within about 10 seconds.",
                }
            ),
            201,
        )

    return app


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _default_data_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "local_data"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Local JSON API that connects the Personal Finance Android app to the desktop tracker"
    )
    parser.add_argument("--data-dir", type=Path, default=_default_data_dir())
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8502)
    parser.add_argument("--household-id", default="home")
    parser.add_argument("--currency", default="AUD")
    parser.add_argument("--pin", default=None, help="Override the PIN (4-12 digits); prefer FINANCE_APP_PIN")
    parser.add_argument("--max-upload-mb", type=int, default=25)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env_pin = os.getenv("FINANCE_APP_PIN")
    data_dir = args.data_dir.resolve()
    try:
        app = create_app(
            data_dir,
            pin=args.pin,
            env_pin=env_pin,
            household_id=args.household_id,
            default_currency=args.currency,
            max_upload_mb=args.max_upload_mb,
        )
    except ValueError as exc:
        parser.error(str(exc))

    pin_from_override = bool((args.pin or "").strip() or (env_pin or "").strip())
    logger.info("Personal Finance API v%d", API_VERSION)
    logger.info("Listening on http://%s:%d", args.host, args.port)
    logger.info("Data directory: %s", data_dir)
    if pin_from_override:
        logger.info("App PIN: supplied by --pin or FINANCE_APP_PIN")
    else:
        logger.info("App PIN: stored in %s", data_dir / ACCESS_FILE_NAME)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "Listening on %s over plain HTTP. Use Tailscale so phone traffic stays encrypted.",
            args.host,
        )

    app.run(host=args.host, port=args.port, threaded=True, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
