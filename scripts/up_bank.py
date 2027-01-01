from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import logging
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import google_drive
from scripts.database_lock import DatabaseBusyError, exclusive_file_lock, open_database
from scripts.ingestion_models import ParsedTransaction
from scripts.local_ingestion import LocalDatabase, LocalSettings, vendor_key_sql
from scripts.transaction_categories import load_category_matcher, normalize_category_id


logger = logging.getLogger("finance-up-bank")

UP_API_BASE_URL = "https://api.up.com.au/api/v1"
UP_SOURCE_SYSTEM = "up_api"
UP_PARSER_NAME = "up_bank_api_v1"
UP_ACCOUNT_ID_DEFAULT = "up"
UP_TOKEN_FILE_NAME = "up_api_token"
UP_SYNC_STATE_FILE_NAME = "up_sync_state.json"
UP_TOKEN_ENV = "UP_API_TOKEN"
UP_TOKEN_FILE_ENV = "UP_API_TOKEN_FILE"
USER_AGENT = "personal-finance-tracker-up-sync/1.0"
DEFAULT_PAGE_SIZE = 100
FULL_SYNC_INTERVAL = timedelta(days=7)
INCREMENTAL_LOOKBACK = timedelta(days=30)
_ACCOUNT_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_]{0,38}[a-z0-9])?$")
_WARNED_TOKEN_FILES: set[Path] = set()


class UpBankError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class UpSyncResult:
    mode: str
    fetched: int
    inserted: int
    updated: int
    unchanged: int
    removed: int
    skipped: int
    recategorized: int
    since: str | None

    @property
    def changed(self) -> bool:
        return bool(self.inserted or self.updated or self.removed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "fetched": self.fetched,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "removed": self.removed,
            "skipped": self.skipped,
            "recategorized": self.recategorized,
            "since": self.since,
        }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clean_token(value: str) -> str:
    token = value.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if any(char.isspace() for char in token):
        raise UpBankError("The Up API token must not contain whitespace")
    return token


def _read_token_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise UpBankError(f"Up API token file not found: {path}") from None
    except OSError as exc:
        raise UpBankError(f"Could not read Up API token file {path}: {exc}") from None

    token = _clean_token(text)
    if not token:
        raise UpBankError(f"Up API token file is empty: {path}")

    resolved = path.resolve()
    if os.name == "posix" and resolved not in _WARNED_TOKEN_FILES:
        try:
            mode = stat.S_IMODE(resolved.stat().st_mode)
        except OSError:
            mode = 0
        if mode & 0o077:
            _WARNED_TOKEN_FILES.add(resolved)
            logger.warning(
                "Up API token file %s is readable by other users; run: chmod 600 %s",
                resolved,
                resolved,
            )
    return token


def find_up_token(data_dir: Path, token_file: Path | None = None) -> str | None:
    if token_file is not None:
        return _read_token_file(Path(token_file).expanduser())
    env_token = os.environ.get(UP_TOKEN_ENV, "")
    if env_token.strip():
        token = _clean_token(env_token)
        if not token:
            raise UpBankError(f"{UP_TOKEN_ENV} is empty")
        return token
    env_file = os.environ.get(UP_TOKEN_FILE_ENV, "").strip()
    if env_file:
        return _read_token_file(Path(env_file).expanduser())
    default_path = Path(data_dir) / UP_TOKEN_FILE_NAME
    if default_path.is_file():
        return _read_token_file(default_path)
    return None


def load_up_token(data_dir: Path, token_file: Path | None = None) -> str:
    token = find_up_token(data_dir, token_file)
    if token is None:
        default_path = Path(data_dir) / UP_TOKEN_FILE_NAME
        raise UpBankError(
            "No Up API token is configured. In the Up app open Data sharing > Personal Access "
            f"Token, generate a token, and save it to {default_path} (chmod 600), or set "
            f"{UP_TOKEN_ENV}."
        )
    return token


def _retry_delay(headers: Any, attempt: int) -> float:
    if headers is not None:
        retry_after = headers.get("Retry-After")
        if retry_after:
            try:
                return max(0.0, min(float(retry_after), 60.0))
            except ValueError:
                pass
    return float(min(2**attempt, 30))


def _error_detail(body: bytes) -> str:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    errors = payload.get("errors")
    if not isinstance(errors, list) or not errors or not isinstance(errors[0], dict):
        return ""
    detail = str(errors[0].get("detail") or errors[0].get("title") or "").strip()
    return f": {detail}" if detail else ""


class UpBankClient:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = UP_API_BASE_URL,
        timeout: float = 30.0,
        opener: Any | None = None,
        sleep: Any = time.sleep,
        max_attempts: int = 4,
    ):
        cleaned = _clean_token(token)
        if not cleaned:
            raise UpBankError("The Up API token is empty")
        self._token = cleaned
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep
        self._max_attempts = max(1, max_attempts)

    def _build_url(self, path: str, params: dict[str, Any] | None = None) -> str:
        url = path if path.startswith(("http://", "https://")) else (
            f"{self.base_url}/{path.lstrip('/')}"
        )
        if params:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{urllib.parse.urlencode(params)}"
        return url

    def _checked_next_url(self, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise UpBankError("Up API returned an invalid pagination link")
        target = urllib.parse.urlsplit(value)
        base = urllib.parse.urlsplit(self.base_url)
        if target.scheme != base.scheme or target.netloc != base.netloc:
            raise UpBankError("Up API returned a pagination link for a different host")
        return value

    def _request_json(self, url: str) -> dict[str, Any]:
        for attempt in range(self._max_attempts):
            request = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                },
                method="GET",
            )
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    body = response.read()
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                headers = exc.headers
                try:
                    body = exc.read()
                except Exception:
                    body = b""
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
                if status in (429, 500, 502, 503, 504) and attempt + 1 < self._max_attempts:
                    delay = _retry_delay(headers, attempt)
                    logger.debug("Up API HTTP %d; retrying in %.1fs", status, delay)
                    self._sleep(delay)
                    continue
                if status == 401:
                    raise UpBankError(
                        "Up API rejected the Personal Access Token (HTTP 401). Generate a new "
                        "token in the Up app under Data sharing.",
                        status=401,
                    ) from None
                detail = _error_detail(body)
                if status == 403:
                    raise UpBankError(
                        f"Up API denied access (HTTP 403){detail}", status=403
                    ) from None
                if status == 429:
                    raise UpBankError(
                        "Up API rate limit reached (HTTP 429); try again shortly.", status=429
                    ) from None
                raise UpBankError(
                    f"Up API request failed (HTTP {status}){detail}", status=status
                ) from None
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
                if attempt + 1 < self._max_attempts:
                    delay = float(min(2**attempt, 30))
                    logger.debug("Up API request error (%s); retrying in %.1fs", exc, delay)
                    self._sleep(delay)
                    continue
                reason = getattr(exc, "reason", exc)
                raise UpBankError(f"Could not reach the Up API: {reason}") from None

            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise UpBankError(f"Up API returned invalid JSON: {exc}") from None
            if not isinstance(payload, dict):
                raise UpBankError("Up API returned an unexpected response")
            return payload
        raise UpBankError("Up API request failed after retries")

    def _iter_pages(
        self, path: str, params: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        url: str | None = self._build_url(path, params)
        visited: set[str] = set()
        while url is not None:
            if url in visited:
                raise UpBankError("Up API pagination loop detected")
            visited.add(url)
            payload = self._request_json(url)
            data = payload.get("data")
            if not isinstance(data, list):
                raise UpBankError("Up API response is missing its data list")
            for resource in data:
                if not isinstance(resource, dict):
                    raise UpBankError("Up API returned an unexpected resource")
                yield resource
            links = payload.get("links")
            if links is None:
                next_link = None
            elif isinstance(links, dict):
                next_link = links.get("next")
            else:
                raise UpBankError("Up API returned invalid pagination links")
            url = self._checked_next_url(next_link)

    def ping(self) -> dict[str, Any]:
        return self._request_json(self._build_url("/util/ping"))

    def iter_accounts(self, *, page_size: int = DEFAULT_PAGE_SIZE) -> Iterator[dict[str, Any]]:
        yield from self._iter_pages("/accounts", {"page[size]": page_size})

    def iter_transactions(
        self,
        *,
        since: str | None = None,
        until: str | None = None,
        status: str | None = "SETTLED",
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Iterator[dict[str, Any]]:
        params: dict[str, Any] = {"page[size]": page_size}
        if status:
            params["filter[status]"] = status
        if since:
            params["filter[since]"] = since
        if until:
            params["filter[until]"] = until
        yield from self._iter_pages("/transactions", params)


def _parse_money(money: Any, transaction_id: str) -> tuple[Decimal, str]:
    if not isinstance(money, dict):
        raise UpBankError(f"Up API transaction {transaction_id} is missing its amount")
    currency = str(money.get("currencyCode") or "AUD").strip().upper()
    raw_base_units = money.get("valueInBaseUnits")
    raw_value = money.get("value")
    try:
        if isinstance(raw_base_units, int) and not isinstance(raw_base_units, bool):
            amount = (Decimal(raw_base_units) / Decimal(100)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        elif raw_value is not None:
            amount = Decimal(str(raw_value).strip()).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            raise UpBankError(f"Up API transaction {transaction_id} has an invalid amount")
    except InvalidOperation as exc:
        raise UpBankError(
            f"Up API transaction {transaction_id} has an invalid amount"
        ) from exc
    if not amount.is_finite():
        raise UpBankError(f"Up API transaction {transaction_id} has an invalid amount")
    return amount, currency


def _transaction_description(attributes: dict[str, Any]) -> str:
    for key in ("description", "rawText", "message"):
        value = attributes.get(key)
        if isinstance(value, str):
            text = " ".join(value.split())
            if text:
                return text[:300]
    transaction_type = attributes.get("transactionType")
    if isinstance(transaction_type, str) and transaction_type.strip():
        return transaction_type.strip()[:300]
    return "Up transaction"


def transaction_from_resource(
    resource: dict[str, Any], account_id: str
) -> ParsedTransaction | None:
    if not isinstance(resource, dict):
        raise UpBankError("Up API returned an unexpected transaction resource")
    if resource.get("type") not in (None, "transactions"):
        raise UpBankError("Up API returned a non-transaction resource")
    transaction_id = resource.get("id")
    if not isinstance(transaction_id, str) or not transaction_id.strip():
        raise UpBankError("Up API transaction is missing its id")
    attributes = resource.get("attributes")
    if not isinstance(attributes, dict):
        raise UpBankError(f"Up API transaction {transaction_id} is missing its attributes")
    if str(attributes.get("status") or "").upper() != "SETTLED":
        return None

    amount, currency = _parse_money(attributes.get("amount"), transaction_id)
    if amount == 0:
        return None
    created_at = _parse_timestamp(attributes.get("createdAt"))
    if created_at is None:
        raise UpBankError(
            f"Up API transaction {transaction_id} has an invalid createdAt timestamp"
        )

    relationships = resource.get("relationships")
    if not isinstance(relationships, dict):
        relationships = {}
    transfer = relationships.get("transferAccount")
    transfer_data = transfer.get("data") if isinstance(transfer, dict) else None
    is_transfer = isinstance(transfer_data, dict) and bool(transfer_data.get("id"))
    if is_transfer:
        transaction_type = "transfer"
    elif amount < 0:
        transaction_type = "expense"
    else:
        transaction_type = "income"

    return ParsedTransaction(
        transaction_date=created_at.date(),
        description=_transaction_description(attributes),
        amount=abs(amount),
        transaction_type=transaction_type,
        currency=currency,
        account_id=account_id,
        source_record_id=transaction_id.strip(),
        status="posted",
        raw={"source_kind": "up_bank_api", "transaction": resource},
    )


def read_sync_state(data_dir: Path) -> dict[str, Any]:
    path = Path(data_dir) / UP_SYNC_STATE_FILE_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_sync_state(data_dir: Path, state: dict[str, Any]) -> None:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / UP_SYNC_STATE_FILE_NAME
    temp = path.with_name(f".{path.name}.{os.urandom(4).hex()}.tmp")
    try:
        temp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def record_up_sync_error(data_dir: Path, message: str, *, now: datetime | None = None) -> None:
    timestamp = now or _utc_now()
    state = read_sync_state(data_dir)
    state["last_error"] = " ".join(str(message).split())[:500]
    state["last_error_at"] = _iso_utc(timestamp)
    _write_sync_state(data_dir, state)


def _snapshot_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return _iso_utc(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def build_up_snapshot(
    settings: LocalSettings, *, updated_at: datetime | None = None
) -> dict[str, Any]:
    if settings.database_path.exists():
        LocalDatabase(settings).bootstrap()
    with open_database(settings.database_path, read_only=True) as connection:
        cursor = connection.execute(
            f"""
            SELECT v.transaction_id, v.transaction_date, v.account_id, v.description,
                   v.counterparty, v.category_input, v.category_id,
                   COALESCE(o.category_id, vco.category_id) AS category_override,
                   v.transaction_type, v.amount, v.signed_amount, v.currency,
                   v.status, v.source_system, v.source_record_id, v.loaded_at
            FROM v_transactions v
            LEFT JOIN transaction_category_overrides o
              ON o.transaction_id = v.transaction_id
            LEFT JOIN vendor_category_overrides vco
              ON vco.household_id = v.household_id
             AND vco.vendor_key = {vendor_key_sql("v")}
            WHERE v.household_id = ? AND v.source_system = ?
            ORDER BY v.transaction_date DESC, v.loaded_at DESC, v.transaction_id
            """,
            [settings.household_id, UP_SOURCE_SYSTEM],
        )
        columns = [description[0] for description in cursor.description]
        rows = cursor.fetchall()
        vendor_rows = connection.execute(
            """
            SELECT vendor_key, category_id
            FROM vendor_category_overrides
            WHERE household_id = ?
            ORDER BY vendor_key
            """,
            [settings.household_id],
        ).fetchall()
    transactions = [
        {
            column: _snapshot_value(value)
            for column, value in zip(columns, row)
        }
        for row in rows
    ]
    vendor_overrides = [
        {"vendor_key": str(vendor_key), "category_id": str(category_id)}
        for vendor_key, category_id in vendor_rows
    ]
    timestamp = updated_at or _utc_now()
    return {
        "schema_version": google_drive.UP_SNAPSHOT_SCHEMA_VERSION,
        "household_id": settings.household_id,
        "source_system": UP_SOURCE_SYSTEM,
        "updated_at": _iso_utc(timestamp),
        "transactions": transactions,
        "vendor_category_overrides": vendor_overrides,
    }


def _snapshot_content_hash(payload: dict[str, Any]) -> str:
    transactions = payload.get("transactions")
    if not isinstance(transactions, list):
        transactions = []
    # loaded_at changes whenever a row is mirrored into another computer's
    # DuckDB. It is not part of the Up transaction content, so ignore it when
    # deciding whether Drive needs a new upload.
    canonical_transactions = sorted(
        (
            {key: value for key, value in item.items() if key != "loaded_at"}
            for item in transactions
            if isinstance(item, dict)
        ),
        key=lambda item: (
            str(item.get("transaction_id") or ""),
            str(item.get("source_record_id") or ""),
            str(item.get("transaction_date") or ""),
        ),
    )
    raw_vendor_overrides = payload.get("vendor_category_overrides")
    canonical_vendor_overrides = sorted(
        (
            {
                "vendor_key": str(item.get("vendor_key") or ""),
                "category_id": str(item.get("category_id") or ""),
            }
            for item in raw_vendor_overrides
            if isinstance(item, dict)
        )
        if isinstance(raw_vendor_overrides, list)
        else [],
        key=lambda item: (item["vendor_key"], item["category_id"]),
    )
    canonical = {
        "schema_version": payload.get("schema_version"),
        "household_id": payload.get("household_id"),
        "source_system": payload.get("source_system"),
        "transactions": canonical_transactions,
        "vendor_category_overrides": canonical_vendor_overrides,
    }
    serialized = json.dumps(
        canonical, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def sync_up_snapshot_to_drive(
    settings: LocalSettings,
    *,
    service: Any | None = None,
    force: bool = False,
    previous_state: dict[str, Any] | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    snapshot = build_up_snapshot(settings, updated_at=generated_at)
    content_hash = _snapshot_content_hash(snapshot)
    state = previous_state if previous_state is not None else read_sync_state(settings.data_dir)
    if (
        not force
        and state.get("drive_snapshot_sha256") == content_hash
        and state.get("drive_file_id")
    ):
        return {
            "uploaded": False,
            "sha256": content_hash,
            "file_id": state.get("drive_file_id"),
        }
    try:
        upload = google_drive.upload_up_snapshot(
            settings.data_dir, snapshot, service=service
        )
    except Exception as exc:
        raise UpBankError(f"Google Drive Up sync failed: {exc}") from exc
    logger.info(
        "Uploaded %d Up transaction(s) to Google Drive snapshot %s",
        len(snapshot["transactions"]),
        upload.file_id,
    )
    return {
        "uploaded": True,
        "sha256": content_hash,
        "drive_sha256": upload.sha256,
        "file_id": upload.file_id,
        "modified_time": upload.modified_time,
    }


def record_drive_sync_state(
    data_dir: Path,
    drive_result: dict[str, Any],
    *,
    now: datetime | None = None,
) -> None:
    state = read_sync_state(data_dir)
    if isinstance(drive_result.get("file_id"), str) and drive_result["file_id"]:
        state["drive_file_id"] = drive_result["file_id"]
    if isinstance(drive_result.get("sha256"), str) and drive_result["sha256"]:
        state["drive_snapshot_sha256"] = drive_result["sha256"]
    if drive_result.get("uploaded"):
        state["drive_uploaded_at"] = _iso_utc(now or _utc_now())
    _write_sync_state(data_dir, state)


def _category_override_from_record(record: dict[str, Any]) -> str | None:
    raw_override = record.get("category_override")
    if raw_override is None:
        return None
    if not isinstance(raw_override, str):
        raise ValueError("category_override is invalid")
    if not raw_override.strip():
        return None
    try:
        return normalize_category_id(raw_override)
    except ValueError as exc:
        raise ValueError("category_override is invalid") from exc


def push_up_snapshot(
    settings: LocalSettings,
    *,
    service: Any | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    if not google_drive.drive_is_configured(settings.data_dir):
        return None
    result = sync_up_snapshot_to_drive(
        settings, service=service, force=force
    )
    record_drive_sync_state(settings.data_dir, result)
    return result


def transaction_from_snapshot_record(record: Any) -> ParsedTransaction:
    if not isinstance(record, dict):
        raise ValueError("record must be an object")
    _category_override_from_record(record)
    raw_date = record.get("transaction_date")
    if not isinstance(raw_date, str) or not raw_date.strip():
        raise ValueError("transaction_date is missing")
    transaction_date = date.fromisoformat(raw_date.strip())
    raw_amount = record.get("amount")
    try:
        amount = Decimal(str(raw_amount).strip()).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("amount is invalid") from exc
    if not amount.is_finite() or amount <= 0:
        raise ValueError("amount is invalid")
    source_record_id = str(record.get("source_record_id") or "").strip()
    if not source_record_id:
        raise ValueError("source_record_id is missing")
    transaction_type = str(record.get("transaction_type") or "").strip()
    if transaction_type not in ("expense", "income", "transfer"):
        raise ValueError("transaction_type is invalid")
    currency = str(record.get("currency") or "").strip().upper()
    if len(currency) != 3:
        raise ValueError("currency is invalid")
    account_id = str(record.get("account_id") or UP_ACCOUNT_ID_DEFAULT).strip()
    if not _ACCOUNT_ID_RE.fullmatch(account_id):
        raise ValueError("account_id is invalid")
    description = " ".join(str(record.get("description") or "").split())[:300]
    if not description:
        description = "Up transaction"
    raw_counterparty = record.get("counterparty")
    counterparty = None
    if isinstance(raw_counterparty, str):
        counterparty = " ".join(raw_counterparty.split())[:120] or None
    raw_category = record.get("category_input")
    category_input = None
    if isinstance(raw_category, str) and raw_category.strip():
        category_input = raw_category.strip().lower()[:60]
    return ParsedTransaction(
        transaction_date=transaction_date,
        description=description,
        amount=amount,
        transaction_type=transaction_type,
        currency=currency,
        account_id=account_id,
        source_record_id=source_record_id,
        counterparty=counterparty,
        category_input=category_input,
        status=str(record.get("status") or "posted"),
        raw={"source_kind": "google_drive_up_snapshot", "transaction": record},
    )


def _vendor_overrides_from_snapshot(snapshot: dict[str, Any]) -> dict[str, str]:
    raw_overrides = snapshot.get("vendor_category_overrides")
    if raw_overrides is None:
        return {}
    if not isinstance(raw_overrides, list):
        raise UpBankError(
            "Google Drive Up snapshot contains an invalid vendor_category_overrides list."
        )
    overrides: dict[str, str] = {}
    for item in raw_overrides:
        if not isinstance(item, dict):
            raise UpBankError(
                "Google Drive Up snapshot contains an invalid vendor_category_override."
            )
        raw_vendor_key = item.get("vendor_key")
        if not isinstance(raw_vendor_key, str) or not raw_vendor_key.strip():
            raise UpBankError(
                "Google Drive Up snapshot contains an invalid vendor_category_override."
            )
        try:
            category_id = normalize_category_id(item.get("category_id"))
        except ValueError as exc:
            raise UpBankError(
                "Google Drive Up snapshot contains an invalid vendor_category_override."
            ) from exc
        overrides[raw_vendor_key.strip().lower()] = category_id
    return overrides


def sync_up_from_drive(
    settings: LocalSettings,
    *,
    service: Any | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not google_drive.drive_is_configured(settings.data_dir):
        return {"synced": False, "reason": "not_configured"}
    try:
        snapshot = google_drive.download_up_snapshot(
            settings.data_dir, service=service
        )
    except Exception as exc:
        raise UpBankError(f"Google Drive Up sync failed: {exc}") from exc
    if snapshot is None:
        return {
            "synced": False,
            "reason": "no_snapshot",
            "remote_transactions": 0,
        }
    snapshot_household = snapshot.get("household_id")
    if snapshot_household != settings.household_id:
        raise UpBankError(
            "Google Drive Up snapshot belongs to household "
            f"{snapshot_household!r}, not {settings.household_id!r}"
        )
    content_hash = _snapshot_content_hash(snapshot)
    state = read_sync_state(settings.data_dir)
    transaction_count = len(snapshot.get("transactions") or [])
    if not force and state.get("drive_snapshot_sha256") == content_hash:
        return {
            "synced": False,
            "reason": "up_to_date",
            "remote_transactions": transaction_count,
            "sha256": content_hash,
        }
    transactions: list[ParsedTransaction] = []
    overrides_by_record_id: dict[str, str] = {}
    vendor_overrides = _vendor_overrides_from_snapshot(snapshot)
    for record in snapshot.get("transactions") or []:
        try:
            transaction = transaction_from_snapshot_record(record)
            category_override = _category_override_from_record(record)
        except (TypeError, ValueError) as exc:
            raise UpBankError(
                f"Google Drive Up snapshot contains an invalid transaction: {exc}"
            ) from exc
        transactions.append(transaction)
        if category_override is not None:
            overrides_by_record_id[transaction.source_record_id] = category_override
    settings.ensure_directories()
    database = LocalDatabase(settings)
    database.bootstrap()
    vendor_changes = database.sync_vendor_category_overrides(vendor_overrides.items())
    counts = database.sync_api_transactions(
        source_system=UP_SOURCE_SYSTEM,
        parser_name=UP_PARSER_NAME,
        transactions=transactions,
        remove_missing=True,
    )
    override_changes = database.sync_api_category_overrides(
        source_system=UP_SOURCE_SYSTEM,
        overrides_by_record_id=overrides_by_record_id,
    )
    recategorized = 0
    if counts["inserted"] or counts["updated"] or counts["removed"]:
        matcher = load_category_matcher(settings.category_rules_path)
        recategorized = database.recategorize_transactions(matcher)
    state["drive_snapshot_sha256"] = content_hash
    state["last_drive_pull_at"] = _iso_utc(now or _utc_now())
    _write_sync_state(settings.data_dir, state)
    logger.info(
        "Synced %d Up transaction(s) from Google Drive: %s",
        len(transactions),
        counts,
    )
    return {
        "synced": True,
        "reason": "imported",
        "remote_transactions": len(transactions),
        "sha256": content_hash,
        "recategorized": recategorized,
        "category_overrides": override_changes,
        "vendor_category_overrides": vendor_changes,
        **counts,
    }


def sync_up_bank(
    settings: LocalSettings,
    token: str | None = None,
    *,
    client: Any | None = None,
    account_id: str = UP_ACCOUNT_ID_DEFAULT,
    full: bool = False,
    now: datetime | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    drive_service: Any | None = None,
) -> UpSyncResult:
    if not _ACCOUNT_ID_RE.fullmatch(account_id):
        raise UpBankError("account_id must be a lowercase slug (a-z, 0-9, underscore)")
    if client is None:
        if token is None:
            token = load_up_token(settings.data_dir)
        client = UpBankClient(token)

    started_at = now or _utc_now()
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    previous_state = read_sync_state(settings.data_dir)
    last_sync_at = _parse_timestamp(previous_state.get("last_sync_at"))
    last_full_sync_at = _parse_timestamp(previous_state.get("last_full_sync_at"))
    if full or last_sync_at is None or last_full_sync_at is None:
        mode = "full"
        since = None
    elif started_at.astimezone(timezone.utc) - last_full_sync_at >= FULL_SYNC_INTERVAL:
        mode = "full"
        since = None
    else:
        mode = "incremental"
        since = _iso_utc(last_sync_at - INCREMENTAL_LOOKBACK)

    resources = list(
        client.iter_transactions(since=since, status="SETTLED", page_size=page_size)
    )
    fetched = len(resources)
    transactions_by_id: dict[str, ParsedTransaction] = {}
    skipped = 0
    for resource in resources:
        transaction = transaction_from_resource(resource, account_id)
        if transaction is None:
            skipped += 1
            continue
        transactions_by_id[transaction.source_record_id] = transaction
    transactions = list(transactions_by_id.values())

    settings.ensure_directories()
    database = LocalDatabase(settings)
    database.bootstrap()
    counts = database.sync_api_transactions(
        source_system=UP_SOURCE_SYSTEM,
        parser_name=UP_PARSER_NAME,
        transactions=transactions,
        remove_missing=(mode == "full"),
    )
    recategorized = 0
    if counts["inserted"] or counts["updated"] or counts["removed"]:
        matcher = load_category_matcher(settings.category_rules_path)
        recategorized = database.recategorize_transactions(matcher)

    result = UpSyncResult(
        mode=mode,
        fetched=fetched,
        inserted=counts["inserted"],
        updated=counts["updated"],
        unchanged=counts["unchanged"],
        removed=counts["removed"],
        skipped=skipped,
        recategorized=recategorized,
        since=since,
    )

    finished_at = now if now is not None else _utc_now()
    if finished_at.tzinfo is None:
        finished_at = finished_at.replace(tzinfo=timezone.utc)
    drive_result = None
    if google_drive.drive_is_configured(settings.data_dir):
        drive_result = sync_up_snapshot_to_drive(
            settings,
            service=drive_service,
            previous_state=previous_state,
            generated_at=finished_at,
        )
    state = {
        key: value
        for key, value in previous_state.items()
        if key not in {"last_error", "last_error_at"}
    }
    state.update(
        {
            "last_sync_at": _iso_utc(finished_at),
            "last_full_sync_at": (
                _iso_utc(finished_at)
                if mode == "full"
                else previous_state.get("last_full_sync_at")
            ),
            "last_mode": mode,
            "last_result": result.as_dict(),
        }
    )
    if drive_result is not None:
        if drive_result.get("file_id"):
            state["drive_file_id"] = drive_result["file_id"]
        if drive_result.get("sha256"):
            state["drive_snapshot_sha256"] = drive_result["sha256"]
        if drive_result.get("uploaded"):
            state["drive_uploaded_at"] = _iso_utc(finished_at)
    _write_sync_state(settings.data_dir, state)

    if result.changed:
        try:
            from scripts.sheets_export import export_if_configured

            export_if_configured(settings.data_dir)
        except Exception:
            logger.exception("Google Sheets export failed; local data remains current")
    return result


UP_SYNC_LOCK_FILE_NAME = ".up_sync.lock"
UP_SYNC_LOCK_TIMEOUT_SECONDS = 60.0


def _clear_up_sync_error(data_dir: Path) -> None:
    state = read_sync_state(data_dir)
    if "last_error" not in state and "last_error_at" not in state:
        return
    state.pop("last_error", None)
    state.pop("last_error_at", None)
    _write_sync_state(data_dir, state)


def _sync_all_sources_locked(
    settings: LocalSettings,
    *,
    account_id: str,
    token: str | None,
    client: Any | None,
    drive_service: Any | None,
    now: datetime | None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "drive_configured": google_drive.drive_is_configured(settings.data_dir),
        "token_configured": False,
        "drive_pull": None,
        "up_sync": None,
        "errors": [],
    }
    errors: list[str] = []
    pull_ok = False
    up_ok = False

    if result["drive_configured"]:
        pull_kwargs: dict[str, Any] = {}
        if drive_service is not None:
            pull_kwargs["service"] = drive_service
        if now is not None:
            pull_kwargs["now"] = now
        try:
            pull = sync_up_from_drive(settings, **pull_kwargs)
        except Exception as exc:
            message = str(exc) or "Google Drive Up sync failed."
            errors.append(message)
            logger.warning("Google Drive Up sync failed: %s", exc)
        else:
            result["drive_pull"] = pull
            pull_ok = True
            if pull.get("synced"):
                logger.info("Up Bank Google Drive sync: %s", pull)
            else:
                logger.debug("Up Bank Google Drive sync: %s", pull)

    token_to_use = token
    if token_to_use is None:
        try:
            token_to_use = find_up_token(settings.data_dir)
        except Exception as exc:
            message = str(exc) or "Up Bank token is unavailable."
            errors.append(message)
            logger.warning("Up Bank sync disabled: %s", exc)
    result["token_configured"] = bool(token_to_use)

    if token_to_use:
        sync_kwargs: dict[str, Any] = {"account_id": account_id}
        if client is not None:
            sync_kwargs["client"] = client
        if drive_service is not None:
            sync_kwargs["drive_service"] = drive_service
        if now is not None:
            sync_kwargs["now"] = now
        try:
            up_result = sync_up_bank(settings, token_to_use, **sync_kwargs)
        except Exception as exc:
            message = str(exc) or "Up Bank sync failed."
            errors.append(message)
            logger.warning("Up Bank sync failed: %s", exc)
        else:
            result["up_sync"] = up_result.as_dict()
            up_ok = True
            if up_result.changed:
                logger.info("Up Bank sync: %s", result["up_sync"])
            else:
                logger.debug("Up Bank sync: %s", result["up_sync"])

    if errors:
        result["errors"] = errors
        try:
            record_up_sync_error(settings.data_dir, " | ".join(errors), now=now)
        except OSError:
            logger.exception("Could not record Up Bank sync error")
    elif pull_ok or up_ok:
        try:
            _clear_up_sync_error(settings.data_dir)
        except OSError:
            logger.exception("Could not clear Up Bank sync error")
    return result


def sync_all_sources(
    settings: LocalSettings,
    *,
    account_id: str = UP_ACCOUNT_ID_DEFAULT,
    token: str | None = None,
    client: Any | None = None,
    drive_service: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Pull Drive data, fetch the latest Up data, then push the snapshot back.

    Both the watcher and the desktop dashboard use this path on startup. A
    cross-process lock keeps their DuckDB and Drive sync state writes ordered.
    """
    from scripts.database_sync import sync_database_copies

    sync_database_copies(settings)
    lock_path = Path(settings.data_dir) / UP_SYNC_LOCK_FILE_NAME
    try:
        with exclusive_file_lock(lock_path, timeout=UP_SYNC_LOCK_TIMEOUT_SECONDS):
            result = _sync_all_sources_locked(
                settings,
                account_id=account_id,
                token=token,
                client=client,
                drive_service=drive_service,
                now=now,
            )
    except DatabaseBusyError:
        message = "Another Up sync is still running in another process."
        try:
            record_up_sync_error(settings.data_dir, message, now=now)
        except OSError:
            logger.exception("Could not record Up Bank sync error")
        return {
            "drive_configured": google_drive.drive_is_configured(settings.data_dir),
            "token_configured": False,
            "drive_pull": None,
            "up_sync": None,
            "errors": [message],
        }
    sync_database_copies(settings)
    return result


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync Up Bank accounts and transactions into the local finance tracker"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--data-dir",
            type=Path,
            default=REPO_ROOT / "local_data",
            help="Local finance data directory (default: repository local_data)",
        )
        subparser.add_argument(
            "--token-file",
            type=Path,
            default=None,
            help="File containing the Up Personal Access Token "
            "(default: UP_API_TOKEN, UP_API_TOKEN_FILE, or <data-dir>/up_api_token)",
        )

    ping_parser = subparsers.add_parser("ping", help="Verify the Up API token")
    add_common(ping_parser)

    sync_parser = subparsers.add_parser(
        "sync", help="Fetch settled Up Bank transactions into DuckDB"
    )
    add_common(sync_parser)
    sync_parser.add_argument("--household-id", default="home")
    sync_parser.add_argument("--account-id", default=UP_ACCOUNT_ID_DEFAULT)
    sync_parser.add_argument(
        "--full",
        action="store_true",
        help="Fetch all settled transactions and remove Up rows no longer returned",
    )
    sync_parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    data_dir = args.data_dir.expanduser().resolve()
    if getattr(args, "page_size", DEFAULT_PAGE_SIZE) < 1:
        print("Error: --page-size must be at least 1", file=sys.stderr)
        return 1
    try:
        token = load_up_token(data_dir, token_file=args.token_file)
        client = UpBankClient(token)
        if args.command == "ping":
            payload = client.ping()
            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
            emoji = str(meta.get("statusEmoji") or "").strip() if meta else ""
            print("Up API token is valid." + (f" {emoji}" if emoji else ""))
            return 0

        settings = LocalSettings(
            data_dir=data_dir,
            household_id=args.household_id.strip().lower(),
        )
        result = sync_up_bank(
            settings,
            token=token,
            client=client,
            account_id=args.account_id,
            full=args.full,
            page_size=args.page_size,
        )
        print(
            f"Up Bank {result.mode} sync complete: {result.fetched} fetched, "
            f"{result.inserted} inserted, {result.updated} updated, "
            f"{result.unchanged} unchanged, {result.removed} removed"
            + (f", {result.skipped} skipped" if result.skipped else "")
            + f"; {result.recategorized} recategorized"
        )
        return 0
    except UpBankError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
