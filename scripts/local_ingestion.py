from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import secrets
import time
import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

import duckdb

from scripts.database_lock import open_database
from scripts.ingestion_models import FileParseError, ParsedTransaction
from scripts.ingestion_parsers import parse_file
from scripts.transaction_categories import (
    CategoryMatcher,
    ensure_category_rules_file,
    load_category_matcher,
    normalize_category_id,
)


logger = logging.getLogger("finance-local-ingestion")

ACCOUNTS_DIR_NAME = "accounts"
LEGACY_INBOX_DIR_NAME = "Inbox"
DATABASE_LOCATION_FILE_NAME = "database-location.json"
DATABASE_PATH_ENV = "FINANCE_DATABASE_PATH"
DATABASE_SYNC_CONFIG_FILE_NAME = "database-sync.json"
DATABASE_SYNC_STATE_FILE_NAME = "database-sync-state.json"
DATABASE_SYNC_BASE_FILE_NAME = "database-sync-base.duckdb"
DEVICE_ID_FILE_NAME = "device-id.json"
REMOTE_DATABASE_PATH_ENV = "FINANCE_REMOTE_DATABASE_PATH"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ACCOUNT_FOLDERS_PATH = REPO_ROOT / "account_folders.json"
ACCOUNT_FOLDERS_ENV = "FINANCE_ACCOUNT_FOLDERS_FILE"
ACCOUNT_FOLDER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]*$")
ACCOUNT_SLUG_MAX = 40


def vendor_key_sql(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return (
        f"COALESCE(NULLIF(LOWER(TRIM({prefix}counterparty)), ''), "
        f"NULLIF(LOWER(TRIM({prefix}description)), ''))"
    )


def slugify(value: str, max_length: int = ACCOUNT_SLUG_MAX) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return slug[:max_length].strip("_")


def account_folders_path() -> Path:
    override = os.environ.get(ACCOUNT_FOLDERS_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_ACCOUNT_FOLDERS_PATH


def _validated_account_folder_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Account folder names must be strings.")
    name = value.strip()
    if (
        not name
        or not ACCOUNT_FOLDER_NAME_PATTERN.fullmatch(name)
        or name.endswith(".")
    ):
        raise ValueError(
            f"Invalid account folder name {value!r}. Use letters, numbers, "
            "spaces, underscores, or hyphens."
        )
    return name


def load_account_folders(path: Path | None = None) -> tuple[str, ...]:
    """Load the tracked skeleton listing account folders to create under the data directory."""
    skeleton_path = path if path is not None else account_folders_path()
    try:
        data = json.loads(skeleton_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"Account folder skeleton not found: {skeleton_path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Account folder skeleton is not valid JSON: {skeleton_path} ({exc.msg})"
        ) from None
    if not isinstance(data, dict) or not isinstance(data.get("folders"), list):
        raise ValueError('Account folder skeleton must contain a "folders" list.')
    folders: list[str] = []
    seen: set[str] = set()
    for entry in data["folders"]:
        name = _validated_account_folder_name(entry)
        key = name.casefold()
        if key in seen:
            raise ValueError(f"Duplicate account folder name in skeleton: {name!r}")
        seen.add(key)
        folders.append(name)
    return tuple(folders)


def ensure_account_folders(accounts_dir: Path, folders: Iterable[str]) -> None:
    """Create missing account folders; existing folders and files are left untouched."""
    accounts_dir.mkdir(parents=True, exist_ok=True)
    for entry in folders:
        name = _validated_account_folder_name(entry)
        target = accounts_dir / name
        if target.exists() and not target.is_dir():
            raise ValueError(f"Account folder path exists but is not a directory: {target}")
        target.mkdir(parents=True, exist_ok=True)


def _write_account_folders(path: Path, folders: Iterable[str]) -> None:
    payload = json.dumps({"folders": list(folders)}, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.urandom(4).hex()}.tmp")
    try:
        temp.write_text(payload, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def add_account_folder(
    raw_name: str,
    *,
    accounts_dir: Path,
    skeleton_path: Path | None = None,
) -> tuple[str, bool]:
    """Add an account folder to the skeleton and create it; returns (folder, newly_added)."""
    folder = slugify(raw_name)
    if not folder:
        raise ValueError("Account name must include at least one letter or number.")
    path = skeleton_path if skeleton_path is not None else account_folders_path()
    folders = list(load_account_folders(path))
    added = folder.casefold() not in {name.casefold() for name in folders}
    ensure_account_folders(accounts_dir, (folder,))
    if added:
        folders.append(folder)
        folders.sort(key=str.casefold)
        _write_account_folders(path, folders)
    return folder, added


def ensure_accounts_directory(data_dir: Path) -> Path:
    """Return the statements folder, migrating a legacy Inbox folder if present."""
    accounts_dir = data_dir / ACCOUNTS_DIR_NAME
    legacy_dir = data_dir / LEGACY_INBOX_DIR_NAME
    if legacy_dir.is_dir():
        if not accounts_dir.exists():
            legacy_dir.rename(accounts_dir)
            logger.info("Renamed legacy Inbox folder to %s", accounts_dir)
        else:
            _merge_directory(legacy_dir, accounts_dir)
            logger.info("Merged legacy Inbox folder into %s", accounts_dir)
    accounts_dir.mkdir(parents=True, exist_ok=True)
    return accounts_dir


def _merge_directory(source_dir: Path, destination_dir: Path) -> None:
    destination_dir.mkdir(parents=True, exist_ok=True)
    for entry in list(source_dir.iterdir()):
        if entry.is_dir():
            _merge_directory(entry, destination_dir / entry.name)
        elif entry.is_file():
            _safe_move(entry, destination_dir)
    try:
        source_dir.rmdir()
    except OSError:
        pass


@dataclass(frozen=True)
class LocalSettings:
    data_dir: Path
    household_id: str = "home"
    default_currency: str = "AUD"
    max_file_size_mb: int = 25
    account_folders: tuple[str, ...] = ()

    @property
    def accounts_dir(self) -> Path:
        return self.data_dir / ACCOUNTS_DIR_NAME

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "Processed"

    @property
    def review_dir(self) -> Path:
        return self.data_dir / "Needs Review"

    @property
    def database_path(self) -> Path:
        configured_path = os.environ.get(DATABASE_PATH_ENV, "").strip()
        if configured_path:
            path = Path(configured_path).expanduser().resolve()
            if not path.parent.is_dir():
                raise FileNotFoundError(
                    f"Local finance database folder is unavailable: {path.parent}"
                )
            return path
        return self.data_dir / "finance.duckdb"

    @property
    def device_id(self) -> str:
        path = self.data_dir / DEVICE_ID_FILE_NAME
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            value = payload.get("device_id") if isinstance(payload, dict) else None
            if isinstance(value, str) and re.fullmatch(r"[0-9a-f-]{36}", value):
                return value
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        value = str(uuid.uuid4())
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            temporary.write_text(json.dumps({"device_id": value}, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return value

    @property
    def remote_database_path(self) -> Path | None:
        configured_path = os.environ.get(REMOTE_DATABASE_PATH_ENV, "").strip()
        sync_config = self.data_dir / DATABASE_SYNC_CONFIG_FILE_NAME
        if not configured_path and sync_config.exists():
            try:
                config = json.loads(sync_config.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"Database sync configuration is not valid: {sync_config}"
                ) from exc
            if not isinstance(config, dict):
                raise ValueError(
                    f"Database sync configuration must be an object: {sync_config}"
                )
            value = config.get("remote_path")
            if value is not None and not isinstance(value, str):
                raise ValueError(
                    "Database sync configuration 'remote_path' must be a string: "
                    f"{sync_config}"
                )
            configured_path = value.strip() if isinstance(value, str) else ""

        if not configured_path and not sync_config.exists():
            legacy_location = self.data_dir / DATABASE_LOCATION_FILE_NAME
            if legacy_location.exists():
                try:
                    location = json.loads(legacy_location.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        f"Database location file is not valid: {legacy_location}"
                    ) from exc
                if (
                    not isinstance(location, dict)
                    or not isinstance(location.get("path"), str)
                    or not location["path"].strip()
                ):
                    raise ValueError(
                        "Database location file must contain a string 'path': "
                        f"{legacy_location}"
                    )
                configured_path = location["path"].strip()

        if not configured_path:
            return None
        return Path(configured_path).expanduser().resolve()

    @property
    def category_rules_path(self) -> Path:
        return self.data_dir / "category_rules.json"

    @property
    def manual_entries_dir(self) -> Path:
        return self.data_dir / "manual_entries"

    def ensure_directories(self) -> None:
        accounts_dir = ensure_accounts_directory(self.data_dir)
        ensure_account_folders(accounts_dir, self.account_folders)
        for directory in (
            self.data_dir,
            self.processed_dir,
            self.review_dir,
            self.manual_entries_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        ensure_category_rules_file(self.category_rules_path)


class LocalDatabase:
    def __init__(self, settings: LocalSettings):
        self.settings = settings

    def bootstrap(self) -> None:
        with self._connect() as connection:
            connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS transactions (
                  transaction_id VARCHAR PRIMARY KEY,
                  household_id VARCHAR NOT NULL,
                  account_id VARCHAR NOT NULL,
                  transaction_date DATE NOT NULL,
                  description VARCHAR,
                  counterparty VARCHAR,
                  category_input VARCHAR,
                  transaction_type VARCHAR NOT NULL,
                  amount DECIMAL(18, 2) NOT NULL,
                  currency VARCHAR NOT NULL,
                  status VARCHAR NOT NULL,
                  source_system VARCHAR NOT NULL,
                  source_record_id VARCHAR,
                  source_file_uri VARCHAR,
                  loaded_at TIMESTAMPTZ NOT NULL,
                  source_payload JSON
                );

                CREATE TABLE IF NOT EXISTS ingestion_files (
                  ingestion_id VARCHAR PRIMARY KEY,
                  household_id VARCHAR NOT NULL,
                  source_path VARCHAR NOT NULL,
                  file_name VARCHAR NOT NULL,
                  file_size_bytes BIGINT,
                  file_sha256 VARCHAR,
                  status VARCHAR NOT NULL,
                  parser VARCHAR,
                  transaction_count BIGINT NOT NULL,
                  error_code VARCHAR,
                  error_message VARCHAR,
                  source_modified_at TIMESTAMPTZ,
                  started_at TIMESTAMPTZ NOT NULL,
                  completed_at TIMESTAMPTZ NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inbox_files (
                  household_id VARCHAR NOT NULL,
                  source_path VARCHAR NOT NULL,
                  file_name VARCHAR NOT NULL,
                  file_size_bytes BIGINT,
                  file_sha256 VARCHAR,
                  status VARCHAR NOT NULL,
                  parser VARCHAR,
                  transaction_count BIGINT NOT NULL,
                  error_code VARCHAR,
                  error_message VARCHAR,
                  source_modified_at TIMESTAMPTZ,
                  synced_at TIMESTAMPTZ NOT NULL,
                  PRIMARY KEY (household_id, source_path)
                );

                CREATE TABLE IF NOT EXISTS inbox_file_sources (
                  household_id VARCHAR NOT NULL,
                  device_id VARCHAR NOT NULL,
                  source_path VARCHAR NOT NULL,
                  file_name VARCHAR NOT NULL,
                  file_size_bytes BIGINT,
                  file_sha256 VARCHAR,
                  status VARCHAR NOT NULL,
                  parser VARCHAR,
                  transaction_count BIGINT NOT NULL,
                  error_code VARCHAR,
                  error_message VARCHAR,
                  source_modified_at TIMESTAMPTZ,
                  synced_at TIMESTAMPTZ NOT NULL,
                  PRIMARY KEY (household_id, device_id, source_path)
                );

                CREATE TABLE IF NOT EXISTS transaction_category_assignments (
                  transaction_id VARCHAR PRIMARY KEY,
                  category_id VARCHAR NOT NULL,
                  rule_name VARCHAR NOT NULL,
                  updated_at TIMESTAMPTZ NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transaction_category_overrides (
                  transaction_id VARCHAR PRIMARY KEY,
                  category_id VARCHAR NOT NULL,
                  updated_at TIMESTAMPTZ NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vendor_category_overrides (
                  household_id VARCHAR NOT NULL,
                  vendor_key VARCHAR NOT NULL,
                  category_id VARCHAR NOT NULL,
                  updated_at TIMESTAMPTZ NOT NULL,
                  PRIMARY KEY (household_id, vendor_key)
                );

                CREATE OR REPLACE VIEW v_transactions AS
                SELECT
                  transactions.*,
                  CASE transactions.transaction_type
                    WHEN 'income' THEN amount
                    WHEN 'expense' THEN -amount
                    ELSE 0
                  END AS signed_amount,
                  DATE_TRUNC('month', transactions.transaction_date)::DATE AS transaction_month,
                  COALESCE(
                    transaction_category_overrides.category_id,
                    vendor_category_overrides.category_id,
                    NULLIF(transactions.category_input, ''),
                    transaction_category_assignments.category_id,
                    'uncategorized'
                  ) AS category_id
                FROM transactions
                LEFT JOIN transaction_category_assignments USING (transaction_id)
                LEFT JOIN transaction_category_overrides USING (transaction_id)
                LEFT JOIN vendor_category_overrides
                  ON vendor_category_overrides.household_id = transactions.household_id
                 AND vendor_category_overrides.vendor_key = {vendor_key_sql("transactions")};

                CREATE OR REPLACE VIEW mart_monthly_cashflow AS
                SELECT
                  household_id,
                  transaction_month,
                  currency,
                  SUM(CASE WHEN transaction_type = 'income' THEN amount ELSE 0 END) AS income_amount,
                  SUM(CASE WHEN transaction_type = 'expense' THEN amount ELSE 0 END) AS expense_amount,
                  SUM(signed_amount) AS net_cashflow_amount,
                  COUNT(*) AS transaction_count
                FROM v_transactions
                WHERE status = 'posted'
                GROUP BY household_id, transaction_month, currency;

                CREATE OR REPLACE VIEW mart_category_spend AS
                SELECT
                  household_id,
                  transaction_month,
                  currency,
                  category_id,
                  SUM(amount) AS expense_amount,
                  COUNT(*) AS transaction_count
                FROM v_transactions
                WHERE status = 'posted' AND transaction_type = 'expense'
                GROUP BY household_id, transaction_month, currency, category_id;

                CREATE OR REPLACE VIEW mart_ingestion_status AS
                SELECT
                  synced_at AS completed_at,
                  file_name,
                  status,
                  parser,
                  transaction_count,
                  error_code,
                  error_message,
                  0::BIGINT AS processing_seconds
                FROM inbox_file_sources;
                """
            )
            connection.execute(
                """
                INSERT INTO inbox_file_sources
                SELECT old.household_id, ?, old.source_path, old.file_name,
                       old.file_size_bytes, old.file_sha256, old.status, old.parser,
                       old.transaction_count, old.error_code, old.error_message,
                       old.source_modified_at, old.synced_at
                FROM inbox_files old
                WHERE NOT EXISTS (
                  SELECT 1 FROM inbox_file_sources current
                  WHERE current.household_id = old.household_id
                    AND current.source_path = old.source_path
                )
                """,
                [self.settings.device_id],
            )
            # Preserve vendor rules created before vendor_category_overrides
            # existed, using the latest per-transaction override for each vendor.
            connection.execute(
                f"""
                INSERT INTO vendor_category_overrides (
                  household_id, vendor_key, category_id, updated_at
                )
                SELECT household_id, vendor_key, category_id, updated_at
                FROM (
                  SELECT
                    t.household_id,
                    {vendor_key_sql("t")} AS vendor_key,
                    o.category_id,
                    o.updated_at,
                    ROW_NUMBER() OVER (
                      PARTITION BY t.household_id, {vendor_key_sql("t")}
                      ORDER BY o.updated_at DESC, t.transaction_id DESC
                    ) AS row_number
                  FROM transaction_category_overrides o
                  JOIN transactions t ON t.transaction_id = o.transaction_id
                ) latest
                WHERE row_number = 1
                  AND vendor_key IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM vendor_category_overrides existing
                    WHERE existing.household_id = latest.household_id
                      AND existing.vendor_key = latest.vendor_key
                  )
                """
            )

    def file_is_unchanged(self, source_file: Path, file_sha256: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM inbox_file_sources
                WHERE household_id = ? AND device_id = ? AND source_path = ? AND file_sha256 = ?
                LIMIT 1
                """,
                [self.settings.household_id, self.settings.device_id, str(source_file.resolve()), file_sha256],
            ).fetchone()
        return row is not None

    def current_files(self) -> dict[str, dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT source_path, file_name, file_size_bytes, file_sha256, status,
                       parser, transaction_count, error_code, error_message,
                       source_modified_at
                FROM inbox_file_sources
                WHERE household_id = ? AND device_id = ?
                """,
                [self.settings.household_id, self.settings.device_id],
            ).fetchall()
        columns = (
            "source_path", "file_name", "file_size_bytes", "file_sha256", "status",
            "parser", "transaction_count", "error_code", "error_message",
            "source_modified_at",
        )
        return {row[0]: dict(zip(columns, row)) for row in rows}

    def recategorize_transactions(self, matcher: CategoryMatcher) -> int:
        now = datetime.now(timezone.utc)
        changed = 0
        with self._connect() as connection:
            connection.begin()
            try:
                connection.execute(
                    """
                    DELETE FROM transaction_category_assignments
                    WHERE transaction_id NOT IN (SELECT transaction_id FROM transactions)
                    """
                )
                connection.execute(
                    """
                    DELETE FROM transaction_category_overrides
                    WHERE transaction_id NOT IN (SELECT transaction_id FROM transactions)
                    """
                )
                rows = connection.execute(
                    """
                    SELECT
                      transactions.transaction_id,
                      transactions.description,
                      transactions.counterparty,
                      transactions.transaction_type,
                      transactions.category_input,
                      transaction_category_assignments.category_id,
                      transaction_category_assignments.rule_name
                    FROM transactions
                    LEFT JOIN transaction_category_assignments USING (transaction_id)
                    WHERE transactions.household_id = ?
                    """,
                    [self.settings.household_id],
                ).fetchall()

                for (
                    transaction_id,
                    description,
                    counterparty,
                    transaction_type,
                    category_input,
                    current_category,
                    current_rule,
                ) in rows:
                    if category_input and category_input.strip():
                        if current_category is not None:
                            connection.execute(
                                "DELETE FROM transaction_category_assignments WHERE transaction_id = ?",
                                [transaction_id],
                            )
                            changed += 1
                        continue

                    match = matcher.match(description, counterparty, transaction_type)
                    if (
                        current_category == match.category_id
                        and current_rule == match.rule_name
                    ):
                        continue
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO transaction_category_assignments VALUES (?, ?, ?, ?)
                        """,
                        [transaction_id, match.category_id, match.rule_name, now],
                    )
                    changed += 1

                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return changed

    def set_category_overrides(self, updates: Iterable[tuple[str, str]]) -> int:
        normalized: dict[str, str] = {}
        for transaction_id, category_id in updates:
            if not isinstance(transaction_id, str) or not transaction_id.strip():
                raise ValueError("transaction_id is required")
            normalized[transaction_id.strip()] = normalize_category_id(category_id)
        if not normalized:
            return 0

        self.bootstrap()
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.begin()
            try:
                transaction_ids = list(normalized)
                placeholders = ", ".join("?" for _ in transaction_ids)
                vendor_expression = vendor_key_sql()
                rows = connection.execute(
                    f"""
                    SELECT transaction_id, {vendor_expression} AS vendor_key
                    FROM transactions
                    WHERE household_id = ? AND transaction_id IN ({placeholders})
                    """,
                    [self.settings.household_id, *transaction_ids],
                ).fetchall()
                found = {str(row[0]) for row in rows}
                missing = sorted(set(normalized) - found)
                if missing:
                    raise ValueError(
                        "Transaction not found in this household: "
                        + ", ".join(missing[:3])
                    )

                vendor_categories: dict[str, str] = {}
                for transaction_id, vendor_key in rows:
                    if vendor_key is None:
                        continue
                    category_id = normalized[str(transaction_id)]
                    vendor_key = str(vendor_key)
                    existing_category = vendor_categories.get(vendor_key)
                    if (
                        existing_category is not None
                        and existing_category != category_id
                    ):
                        raise ValueError(
                            "Transactions from the same vendor must use the same category."
                        )
                    vendor_categories[vendor_key] = category_id

                expanded = dict(normalized)
                if vendor_categories:
                    vendor_keys = list(vendor_categories)
                    vendor_placeholders = ", ".join("?" for _ in vendor_keys)
                    matching_rows = connection.execute(
                        f"""
                        SELECT transaction_id, {vendor_expression} AS vendor_key
                        FROM transactions
                        WHERE household_id = ?
                          AND {vendor_expression} IN ({vendor_placeholders})
                        """,
                        [self.settings.household_id, *vendor_keys],
                    ).fetchall()
                    for transaction_id, vendor_key in matching_rows:
                        expanded[str(transaction_id)] = vendor_categories[
                            str(vendor_key)
                        ]
                    for vendor_key, category_id in vendor_categories.items():
                        connection.execute(
                            """
                            INSERT OR REPLACE INTO vendor_category_overrides
                            VALUES (?, ?, ?, ?)
                            """,
                            [self.settings.household_id, vendor_key, category_id, now],
                        )

                for transaction_id, category_id in expanded.items():
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO transaction_category_overrides
                        VALUES (?, ?, ?)
                        """,
                        [transaction_id, category_id, now],
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return len(expanded)

    def sync_api_category_overrides(
        self,
        *,
        source_system: str,
        overrides_by_record_id: dict[str, str],
    ) -> int:
        validated: dict[str, str] = {}
        for record_id, category_id in overrides_by_record_id.items():
            if not isinstance(record_id, str) or not record_id.strip():
                raise ValueError("source_record_id is required")
            validated[record_id.strip()] = normalize_category_id(category_id)

        self.bootstrap()
        now = datetime.now(timezone.utc)
        changed = 0
        with self._connect() as connection:
            connection.begin()
            try:
                rows = connection.execute(
                    """
                    SELECT t.transaction_id, t.source_record_id, o.category_id
                    FROM transactions t
                    LEFT JOIN transaction_category_overrides o
                      ON o.transaction_id = t.transaction_id
                    WHERE t.household_id = ? AND t.source_system = ?
                    """,
                    [self.settings.household_id, source_system],
                ).fetchall()
                for transaction_id, source_record_id, current_category in rows:
                    desired = (
                        validated.get(str(source_record_id))
                        if source_record_id is not None
                        else None
                    )
                    if desired is None:
                        if current_category is not None:
                            connection.execute(
                                "DELETE FROM transaction_category_overrides "
                                "WHERE transaction_id = ?",
                                [transaction_id],
                            )
                            changed += 1
                    elif current_category != desired:
                        connection.execute(
                            """
                            INSERT OR REPLACE INTO transaction_category_overrides
                            VALUES (?, ?, ?)
                            """,
                            [transaction_id, desired, now],
                        )
                        changed += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return changed

    def sync_vendor_category_overrides(
        self, overrides: Iterable[tuple[str, str]]
    ) -> int:
        validated: dict[str, str] = {}
        for vendor_key, category_id in overrides:
            if not isinstance(vendor_key, str) or not vendor_key.strip():
                raise ValueError("vendor_key is required")
            validated[vendor_key.strip().lower()] = normalize_category_id(category_id)
        if not validated:
            return 0

        self.bootstrap()
        now = datetime.now(timezone.utc)
        changed = 0
        with self._connect() as connection:
            connection.begin()
            try:
                for vendor_key, category_id in validated.items():
                    row = connection.execute(
                        """
                        SELECT category_id
                        FROM vendor_category_overrides
                        WHERE household_id = ? AND vendor_key = ?
                        """,
                        [self.settings.household_id, vendor_key],
                    ).fetchone()
                    if row is not None and row[0] == category_id:
                        continue
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO vendor_category_overrides
                        VALUES (?, ?, ?, ?)
                        """,
                        [self.settings.household_id, vendor_key, category_id, now],
                    )
                    changed += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return changed

    def upsert_manual_transaction(self, entry: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.begin()
            try:
                connection.execute(
                    "DELETE FROM transactions WHERE transaction_id = ?",
                    [entry["transaction_id"]],
                )
                connection.execute(
                    "DELETE FROM transaction_category_assignments WHERE transaction_id = ?",
                    [entry["transaction_id"]],
                )
                connection.execute(
                    "DELETE FROM transaction_category_overrides WHERE transaction_id = ?",
                    [entry["transaction_id"]],
                )
                connection.execute(
                    """
                    INSERT INTO transactions (
                      transaction_id, household_id, account_id, transaction_date,
                      description, counterparty, category_input, transaction_type,
                      amount, currency, status, source_system, source_record_id,
                      source_file_uri, loaded_at, source_payload
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        entry["transaction_id"],
                        entry["household_id"],
                        entry["account_id"],
                        entry["transaction_date"],
                        entry["description"],
                        entry["counterparty"],
                        entry["category_input"],
                        entry["transaction_type"],
                        entry["amount"],
                        entry["currency"],
                        "posted",
                        "mobile_manual",
                        entry["transaction_id"],
                        None,
                        now,
                        json.dumps({"origin": "mobile_manual", "entry": entry}, default=str),
                    ],
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def sync_api_transactions(
        self,
        *,
        source_system: str,
        parser_name: str,
        transactions: list[ParsedTransaction],
        remove_missing: bool = False,
    ) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        counts = {"inserted": 0, "updated": 0, "unchanged": 0, "removed": 0}
        with self._connect() as connection:
            connection.begin()
            try:
                rows = connection.execute(
                    """
                    SELECT transaction_id, source_record_id, account_id, transaction_date,
                           description, counterparty, category_input, transaction_type,
                           amount, currency, status, source_payload
                    FROM transactions
                    WHERE household_id = ? AND source_system = ?
                    """,
                    [self.settings.household_id, source_system],
                ).fetchall()
                existing: dict[str, tuple[Any, ...]] = {}
                for row in rows:
                    if row[1] is not None:
                        existing[str(row[1])] = row

                for transaction in transactions:
                    payload = {
                        "parser": parser_name,
                        "record": transaction.raw,
                        "source_system": source_system,
                    }
                    payload_text = json.dumps(payload, default=str, sort_keys=True)
                    transaction_id = str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"finance-api:{self.settings.household_id}:{source_system}:"
                            f"{transaction.source_record_id}",
                        )
                    )
                    old = existing.get(transaction.source_record_id)
                    if old is not None and self._api_transaction_matches(old, transaction, payload):
                        counts["unchanged"] += 1
                        continue

                    if old is not None:
                        old_id = str(old[0])
                        connection.execute(
                            "DELETE FROM transactions WHERE transaction_id IN (?, ?)",
                            [old_id, transaction_id],
                        )
                        connection.execute(
                            "DELETE FROM transaction_category_assignments WHERE transaction_id = ?",
                            [old_id],
                        )
                        if old_id != transaction_id:
                            connection.execute(
                                "DELETE FROM transaction_category_overrides "
                                "WHERE transaction_id = ?",
                                [old_id],
                            )
                        counts["updated"] += 1
                    else:
                        connection.execute(
                            "DELETE FROM transactions WHERE transaction_id = ?",
                            [transaction_id],
                        )
                        counts["inserted"] += 1

                    connection.execute(
                        """
                        INSERT INTO transactions (
                          transaction_id, household_id, account_id, transaction_date,
                          description, counterparty, category_input, transaction_type,
                          amount, currency, status, source_system, source_record_id,
                          source_file_uri, loaded_at, source_payload
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            transaction_id,
                            self.settings.household_id,
                            transaction.account_id,
                            transaction.transaction_date,
                            transaction.description,
                            transaction.counterparty,
                            transaction.category_input,
                            transaction.transaction_type,
                            transaction.amount,
                            transaction.currency,
                            transaction.status,
                            source_system,
                            transaction.source_record_id,
                            f"api://{source_system}/{transaction.source_record_id}",
                            now,
                            payload_text,
                        ],
                    )

                if remove_missing:
                    keep = {transaction.source_record_id for transaction in transactions}
                    for record_id, row in existing.items():
                        if record_id in keep:
                            continue
                        old_id = str(row[0])
                        connection.execute(
                            "DELETE FROM transactions WHERE transaction_id = ?",
                            [old_id],
                        )
                        connection.execute(
                            "DELETE FROM transaction_category_assignments WHERE transaction_id = ?",
                            [old_id],
                        )
                        connection.execute(
                            "DELETE FROM transaction_category_overrides "
                            "WHERE transaction_id = ?",
                            [old_id],
                        )
                        counts["removed"] += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return counts

    @staticmethod
    def _api_transaction_matches(
        row: tuple[Any, ...],
        transaction: ParsedTransaction,
        payload: dict[str, Any],
    ) -> bool:
        try:
            existing_payload = json.loads(row[11]) if row[11] else None
        except (TypeError, ValueError):
            return False
        return (
            row[2] == transaction.account_id
            and row[3] == transaction.transaction_date
            and row[4] == transaction.description
            and row[5] == transaction.counterparty
            and row[6] == transaction.category_input
            and row[7] == transaction.transaction_type
            and Decimal(row[8]) == transaction.amount
            and row[9] == transaction.currency
            and row[10] == transaction.status
            and existing_payload == payload
        )

    def sync_success(
        self,
        source_file: Path,
        file_sha256: str,
        parser_name: str,
        transactions: list[ParsedTransaction],
        started_at: datetime,
    ) -> str:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.begin()
            try:
                self._remove_current_file(connection, str(source_file.resolve()))
                existing_owner = connection.execute(
                    """
                    SELECT 1
                    FROM inbox_file_sources
                    WHERE household_id = ? AND file_sha256 = ? AND status = 'processed'
                      AND NOT (device_id = ? AND source_path = ?)
                    LIMIT 1
                    """,
                    [
                        self.settings.household_id,
                        file_sha256,
                        self.settings.device_id,
                        str(source_file.resolve()),
                    ],
                ).fetchone()
                status = "duplicate" if existing_owner else "processed"

                if existing_owner:
                    self._upsert_current_file(
                        connection, source_file, file_sha256, status, parser_name,
                        len(transactions), None, None, now,
                    )
                    self._insert_event(
                        connection, source_file, status, started_at,
                        file_sha256=file_sha256, parser_name=parser_name,
                    )
                    connection.commit()
                    return status

                for index, transaction in enumerate(transactions, start=1):
                    transaction_id = str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"finance-import:{self.settings.household_id}:{transaction.account_id}:"
                            f"{file_sha256}:{transaction.source_record_id}:{index}",
                        )
                    )
                    connection.execute(
                        "DELETE FROM transactions WHERE transaction_id = ?",
                        [transaction_id],
                    )
                    connection.execute(
                        """
                        INSERT INTO transactions VALUES (
                          ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                        ) ON CONFLICT (transaction_id) DO NOTHING
                        """,
                        [
                            transaction_id,
                            self.settings.household_id,
                            transaction.account_id,
                            transaction.transaction_date,
                            transaction.description,
                            transaction.counterparty,
                            transaction.category_input,
                            transaction.transaction_type,
                            transaction.amount,
                            transaction.currency,
                            transaction.status,
                            "local_pdf" if source_file.suffix.lower() == ".pdf" else "local_csv",
                            transaction.source_record_id,
                            source_file.resolve().as_uri(),
                            now,
                            json.dumps(
                                {
                                    "file_sha256": file_sha256,
                                    "parser": parser_name,
                                    "record": transaction.raw,
                                }
                            ),
                        ],
                    )
                self._upsert_current_file(
                    connection, source_file, file_sha256, status, parser_name,
                    len(transactions), None, None, now,
                )
                self._insert_event(
                    connection,
                    source_file,
                    status,
                    started_at,
                    file_sha256=file_sha256,
                    parser_name=parser_name,
                    transaction_count=len(transactions),
                )
                connection.commit()
                return status
            except Exception:
                connection.rollback()
                raise

    def sync_rejection(
        self,
        source_file: Path,
        started_at: datetime,
        file_sha256: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.begin()
            try:
                self._remove_current_file(connection, str(source_file.resolve()))
                self._upsert_current_file(
                    connection, source_file, file_sha256, "needs_review", None, 0,
                    error_code, error_message, datetime.now(timezone.utc),
                )
                self._insert_event(
                    connection, source_file, "needs_review", started_at,
                    file_sha256=file_sha256, error_code=error_code,
                    error_message=error_message,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def remove_missing_file(self, state: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.begin()
            try:
                self._remove_current_file(connection, state["source_path"])
                self._insert_event_values(
                    connection=connection,
                    source_path=state["source_path"],
                    file_name=state["file_name"],
                    file_size_bytes=state["file_size_bytes"],
                    file_sha256=state["file_sha256"],
                    status="removed",
                    parser_name=state["parser"],
                    transaction_count=0,
                    error_code=None,
                    error_message=None,
                    source_modified_at=state["source_modified_at"],
                    started_at=now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _remove_current_file(
        self, connection: duckdb.DuckDBPyConnection, source_path: str
    ) -> None:
        state = connection.execute(
            """
            SELECT file_sha256, status
                FROM inbox_file_sources
                WHERE household_id = ? AND device_id = ? AND source_path = ?
                """,
                [self.settings.household_id, self.settings.device_id, source_path],
        ).fetchone()
        if state is None:
            return

        file_sha256, status = state
        if status == "processed":
            replacement = connection.execute(
                """
                SELECT source_path, device_id
                FROM inbox_file_sources
                WHERE household_id = ? AND file_sha256 = ? AND status IN ('processed', 'duplicate')
                  AND NOT (device_id = ? AND source_path = ?)
                ORDER BY source_path, device_id
                LIMIT 1
                """,
                [
                    self.settings.household_id,
                    file_sha256,
                    self.settings.device_id,
                    source_path,
                ],
            ).fetchone()
            old_uri = Path(source_path).resolve().as_uri()
            if replacement:
                replacement_path, replacement_device_id = replacement
                replacement_uri = Path(replacement_path).resolve().as_uri()
                connection.execute(
                    "UPDATE transactions SET source_file_uri = ? WHERE source_file_uri = ?",
                    [replacement_uri, old_uri],
                )
                connection.execute(
                    """
                    UPDATE inbox_file_sources
                    SET status = 'processed', synced_at = ?
                    WHERE household_id = ? AND device_id = ? AND source_path = ?
                    """,
                    [
                        datetime.now(timezone.utc),
                        self.settings.household_id,
                        replacement_device_id,
                        replacement_path,
                    ],
                )
            else:
                connection.execute(
                    "DELETE FROM transactions WHERE source_file_uri = ?",
                    [old_uri],
                )

        connection.execute(
            "DELETE FROM inbox_file_sources WHERE household_id = ? AND device_id = ? AND source_path = ?",
            [self.settings.household_id, self.settings.device_id, source_path],
        )

    def _upsert_current_file(
        self,
        connection: duckdb.DuckDBPyConnection,
        source_file: Path,
        file_sha256: str | None,
        status: str,
        parser_name: str | None,
        transaction_count: int,
        error_code: str | None,
        error_message: str | None,
        synced_at: datetime,
    ) -> None:
        stat = source_file.stat()
        connection.execute(
            """
            INSERT OR REPLACE INTO inbox_file_sources VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                self.settings.household_id,
                self.settings.device_id,
                str(source_file.resolve()),
                _accounts_relative_name(source_file, self.settings.accounts_dir),
                stat.st_size,
                file_sha256,
                status,
                parser_name,
                transaction_count,
                error_code,
                (error_message or "")[:4000] or None,
                datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                synced_at,
            ],
        )

    def _insert_event(
        self,
        connection: duckdb.DuckDBPyConnection,
        source_file: Path,
        status: str,
        started_at: datetime,
        file_sha256: str | None = None,
        parser_name: str | None = None,
        transaction_count: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        stat = source_file.stat()
        self._insert_event_values(
            connection=connection,
            source_path=str(source_file.resolve()),
            file_name=_accounts_relative_name(source_file, self.settings.accounts_dir),
            file_size_bytes=stat.st_size,
            file_sha256=file_sha256,
            status=status,
            parser_name=parser_name,
            transaction_count=transaction_count,
            error_code=error_code,
            error_message=error_message,
            source_modified_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
            started_at=started_at,
        )

    def _insert_event_values(
        self,
        connection: duckdb.DuckDBPyConnection,
        source_path: str,
        file_name: str,
        file_size_bytes: int | None,
        file_sha256: str | None,
        status: str,
        parser_name: str | None,
        transaction_count: int,
        error_code: str | None,
        error_message: str | None,
        source_modified_at: datetime | None,
        started_at: datetime,
    ) -> None:
        connection.execute(
            """
            INSERT INTO ingestion_files VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                str(uuid.uuid4()),
                self.settings.household_id,
                source_path,
                file_name,
                file_size_bytes,
                file_sha256,
                status,
                parser_name,
                transaction_count,
                error_code,
                (error_message or "")[:4000] or None,
                source_modified_at,
                started_at,
                datetime.now(timezone.utc),
            ],
        )

    def _connect(self):
        return open_database(self.settings.database_path, read_only=False)


class LocalIngestionPipeline:
    def __init__(self, settings: LocalSettings):
        self.settings = settings
        self.settings.ensure_directories()
        self._restore_legacy_files()
        from scripts.database_sync import sync_database_copies

        self.database_sync_result = sync_database_copies(settings)
        self.database = LocalDatabase(settings)
        self._database_ready = False
        if self._can_open_local_database():
            self.database.bootstrap()
            self._database_ready = True

    def _can_open_local_database(self) -> bool:
        return not (
            self.database_sync_result.action == "remote_unavailable"
            and not self.settings.database_path.is_file()
        )

    def _restore_legacy_files(self) -> None:
        for legacy_dir in (self.settings.processed_dir, self.settings.review_dir):
            for source_file in legacy_dir.iterdir():
                if source_file.is_file():
                    restored = _safe_move(source_file, self.settings.accounts_dir)
                    logger.info("Restored legacy file to accounts: %s", restored.name)

    def run_once(self) -> dict[str, int]:
        from scripts.database_sync import sync_database_copies

        self.database_sync_result = sync_database_copies(self.settings)
        summary = {
            "seen": 0,
            "processed": 0,
            "duplicate": 0,
            "needs_review": 0,
            "unchanged": 0,
            "removed": 0,
            "manual_added": 0,
            "manual_invalid": 0,
            "recategorized": 0,
            "errors": 0,
            "sheets_exported": 0,
            "sheets_export_errors": 0,
        }
        if not self._can_open_local_database():
            logger.warning(
                "Waiting for the shared database before processing local files; "
                "no empty local database was created."
            )
            return summary
        if not self._database_ready or self.database_sync_result.action in {
            "remote_to_local",
            "merged",
        }:
            self.database.bootstrap()
            self._database_ready = True
        files = sorted(
            (path for path in self.settings.accounts_dir.rglob("*") if path.is_file()),
            key=lambda path: path.stat().st_mtime,
        )
        current_paths = {str(path.resolve()) for path in files}
        for source_path, state in self.database.current_files().items():
            if source_path not in current_paths:
                try:
                    self.database.remove_missing_file(state)
                    summary["removed"] += 1
                    logger.info("Removed transactions for deleted file: %s", state["file_name"])
                except Exception:
                    summary["errors"] += 1
                    logger.exception("Failed to remove deleted file from the database: %s", source_path)

        for source_file in files:
            summary["seen"] += 1
            try:
                status = self._process(source_file)
                summary[status] += 1
            except Exception:
                summary["errors"] += 1
                logger.exception(
                    "Transient failure processing %s; leaving it in accounts",
                    _accounts_relative_name(source_file, self.settings.accounts_dir),
                )

        self._drain_manual_entries(summary)

        try:
            matcher = load_category_matcher(self.settings.category_rules_path)
            summary["recategorized"] = self.database.recategorize_transactions(matcher)
            if summary["recategorized"]:
                logger.info(
                    "Updated categories for %d transaction(s)", summary["recategorized"]
                )
        except (OSError, ValueError):
            summary["errors"] += 1
            logger.exception(
                "Could not apply category rules from %s",
                self.settings.category_rules_path,
            )

        database_changed = any(
            summary[key]
            for key in (
                "processed",
                "duplicate",
                "needs_review",
                "removed",
                "manual_added",
                "recategorized",
            )
        )
        if database_changed:
            try:
                from scripts.sheets_export import export_if_configured

                if export_if_configured(self.settings.data_dir):
                    summary["sheets_exported"] = 1
            except Exception:
                summary["sheets_export_errors"] = 1
                logger.exception("Google Sheets export failed; local data remains current")
        self.database_sync_result = sync_database_copies(self.settings)
        if self.database_sync_result.action in {"local_to_remote", "remote_to_local"}:
            logger.info("Database sync: %s", self.database_sync_result.message)
        return summary

    def _drain_manual_entries(self, summary: dict[str, int]) -> None:
        entries_dir = self.settings.manual_entries_dir
        if not entries_dir.is_dir():
            return
        for path in sorted(entries_dir.glob("*.json"), key=lambda item: item.name):
            if not path.is_file():
                continue
            try:
                entry = _parse_manual_entry(path, self.settings)
            except ValueError as exc:
                try:
                    target = _quarantine_manual_entry(path)
                except OSError:
                    summary["errors"] += 1
                    logger.exception("Could not quarantine invalid manual entry %s", path.name)
                else:
                    summary["manual_invalid"] += 1
                    logger.warning(
                        "Quarantined invalid manual entry %s as %s (%s)",
                        path.name,
                        target.name,
                        exc,
                    )
                continue
            except OSError:
                summary["errors"] += 1
                logger.exception("Could not read manual entry %s; will retry", path.name)
                continue

            try:
                self.database.upsert_manual_transaction(entry)
            except Exception:
                summary["errors"] += 1
                logger.exception("Failed to import manual entry %s; will retry", path.name)
                continue

            try:
                path.unlink()
            except OSError:
                summary["errors"] += 1
                logger.exception(
                    "Imported manual transaction %s but could not remove %s",
                    entry["transaction_id"],
                    path.name,
                )
            else:
                summary["manual_added"] += 1
                logger.info(
                    "Imported manual %s transaction %s (%s %.2f %s)",
                    entry["transaction_type"],
                    entry["transaction_id"],
                    entry["account_id"],
                    entry["amount"],
                    entry["currency"],
                )

    def _process(self, source_file: Path) -> str:
        started_at = datetime.now(timezone.utc)
        content = source_file.read_bytes()
        file_sha256 = hashlib.sha256(content).hexdigest()
        if self.database.file_is_unchanged(source_file, file_sha256):
            return "unchanged"

        try:
            account_id = _account_id_from_folder(source_file, self.settings.accounts_dir)
        except FileParseError as exc:
            return self._reject(source_file, started_at, exc.code, str(exc), file_sha256)

        if source_file.stat().st_size > self.settings.max_file_size_mb * 1024 * 1024:
            return self._reject(
                source_file,
                started_at,
                "file_too_large",
                f"File exceeds {self.settings.max_file_size_mb} MB",
                file_sha256,
            )

        try:
            result = parse_file(
                source_file.name,
                _mime_type(source_file),
                content,
                account_id,
                self.settings.default_currency,
            )
        except FileParseError as exc:
            return self._reject(source_file, started_at, exc.code, str(exc), file_sha256)

        transactions = [
            replace(transaction, account_id=account_id)
            for transaction in result.transactions
        ]
        status = self.database.sync_success(
            source_file, file_sha256, result.parser_name, transactions, started_at
        )
        logger.info(
            "Synced %s to account %s: %d transaction(s), status=%s",
            _accounts_relative_name(source_file, self.settings.accounts_dir),
            account_id,
            len(transactions),
            status,
        )
        return status

    def _reject(
        self,
        source_file: Path,
        started_at: datetime,
        error_code: str,
        error_message: str,
        file_sha256: str | None = None,
    ) -> str:
        self.database.sync_rejection(
            source_file,
            started_at,
            file_sha256=file_sha256,
            error_code=error_code,
            error_message=error_message,
        )
        logger.warning(
            "Needs Review (kept in accounts): %s (%s)",
            _accounts_relative_name(source_file, self.settings.accounts_dir),
            error_message,
        )
        return "needs_review"


_ACCOUNT_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_]{0,38}[a-z0-9])?$")
_CATEGORY_ID_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_WHITESPACE_RE = re.compile(r"\s+")


def _parse_manual_entry(path: Path, settings: LocalSettings) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise ValueError("entry must be a JSON object")

    transaction_id = _manual_transaction_id(payload.get("transaction_id"))
    household_id = str(payload.get("household_id") or "").strip().lower()
    if household_id != settings.household_id:
        raise ValueError(
            f"household_id {household_id!r} does not match {settings.household_id!r}"
        )

    account_id = payload.get("account_id")
    if not isinstance(account_id, str) or not _ACCOUNT_ID_RE.fullmatch(account_id):
        raise ValueError("account_id must be a lowercase slug (a-z, 0-9, underscore)")

    raw_date = payload.get("transaction_date")
    if not isinstance(raw_date, str):
        raise ValueError("transaction_date must be an ISO date (YYYY-MM-DD)")
    try:
        transaction_date = date.fromisoformat(raw_date)
    except ValueError as exc:
        raise ValueError("transaction_date must be an ISO date (YYYY-MM-DD)") from exc
    if not 1970 <= transaction_date.year <= 2100:
        raise ValueError("transaction_date is outside the supported range")

    description = payload.get("description")
    if not isinstance(description, str):
        raise ValueError("description is required")
    description = _WHITESPACE_RE.sub(" ", description).strip()
    if not description:
        raise ValueError("description is required")
    if len(description) > 300:
        raise ValueError("description is too long")

    counterparty = payload.get("counterparty")
    if counterparty is not None and not isinstance(counterparty, str):
        raise ValueError("counterparty must be a string")
    counterparty = _WHITESPACE_RE.sub(" ", counterparty or "").strip() or None
    if counterparty and len(counterparty) > 120:
        raise ValueError("counterparty is too long")

    category_input = payload.get("category_input")
    if category_input is not None and not isinstance(category_input, str):
        raise ValueError("category_input must be a string")
    category_text = (category_input or "").strip().lower()
    if category_text:
        if len(category_text) > 60 or not _CATEGORY_ID_RE.fullmatch(category_text):
            raise ValueError("category_input must be a lowercase slug")
        category_input = category_text
    else:
        category_input = None

    transaction_type = payload.get("transaction_type")
    if transaction_type not in ("expense", "income"):
        raise ValueError("transaction_type must be 'expense' or 'income'")

    amount = _manual_amount(payload.get("amount"))

    currency = payload.get("currency")
    if not isinstance(currency, str):
        raise ValueError("currency must be a three-letter code")
    currency = currency.strip().upper()
    if not _CURRENCY_RE.fullmatch(currency):
        raise ValueError("currency must be a three-letter code")

    return {
        "transaction_id": transaction_id,
        "household_id": household_id,
        "account_id": account_id,
        "transaction_date": transaction_date,
        "description": description,
        "counterparty": counterparty,
        "category_input": category_input,
        "transaction_type": transaction_type,
        "amount": amount,
        "currency": currency,
    }


def _manual_transaction_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("transaction_id is required")
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError as exc:
        raise ValueError("transaction_id must be a UUID") from exc


def _manual_amount(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError("amount must be a positive number")
    if not isinstance(value, (int, float, str)):
        raise ValueError("amount must be a positive number")
    text = str(value).strip()
    if not text:
        raise ValueError("amount must be a positive number")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("amount must be a positive number") from exc
    if not amount.is_finite():
        raise ValueError("amount must be a positive number")
    if amount <= 0 or amount > Decimal("1000000000"):
        raise ValueError("amount must be greater than 0 and at most 1000000000")
    rounded = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded <= 0:
        raise ValueError("amount must be at least 0.01")
    return rounded


def _quarantine_manual_entry(path: Path) -> Path:
    target = path.with_name(f"{path.name}.invalid")
    counter = 1
    while target.exists():
        target = path.with_name(f"{path.name}.{counter}.invalid")
        counter += 1
    os.replace(path, target)
    return target


def _accounts_relative_name(source_file: Path, accounts_dir: Path) -> str:
    return source_file.resolve().relative_to(accounts_dir.resolve()).as_posix()


def _account_id_from_folder(source_file: Path, accounts_dir: Path) -> str:
    relative_path = source_file.resolve().relative_to(accounts_dir.resolve())
    if len(relative_path.parts) < 2:
        raise FileParseError(
            "missing_account_folder",
            "Place the file inside accounts/<account_id>/ so its account is unambiguous",
        )

    folder_name = relative_path.parts[0]
    account_id = re.sub(r"[^a-z0-9]+", "_", folder_name.strip().lower()).strip("_")
    if not account_id:
        raise FileParseError(
            "invalid_account_folder",
            f"Account folder {folder_name!r} does not produce a valid account ID",
        )
    return account_id


def _safe_move(source_file: Path, destination_dir: Path) -> Path:
    destination = destination_dir / source_file.name
    if destination.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        counter = 1
        while destination.exists():
            destination = destination_dir / f"{source_file.stem}_{stamp}_{counter}{source_file.suffix}"
            counter += 1
    return Path(shutil.move(str(source_file), str(destination)))


def _mime_type(path: Path) -> str:
    return {".csv": "text/csv", ".pdf": "application/pdf"}.get(
        path.suffix.lower(), "application/x-unsupported"
    )


def _default_data_dir() -> Path:
    return REPO_ROOT / "local_data"


def _sync_up_if_configured(settings: LocalSettings, account_id: str) -> dict[str, Any] | None:
    from scripts import up_bank

    try:
        outcome = up_bank.sync_all_sources(settings, account_id=account_id)
    except Exception as exc:
        logger.warning("Up Bank sync failed: %s", exc)
        try:
            up_bank.record_up_sync_error(settings.data_dir, str(exc))
        except OSError:
            logger.exception("Could not record Up Bank sync error")
        return None
    summary = outcome.get("up_sync")
    return summary if isinstance(summary, dict) else None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Watch a local folder for finance CSV/PDF files and sync Up Bank"
    )
    parser.add_argument("--data-dir", type=Path, default=_default_data_dir())
    parser.add_argument("--household-id", default="home")
    parser.add_argument("--currency", default="AUD")
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--account-folders",
        type=Path,
        default=None,
        help="JSON skeleton listing account folders to create under the data directory "
        "(default: account_folders.json)",
    )
    parser.add_argument(
        "--up-sync-interval",
        type=int,
        default=300,
        help="Seconds between automatic Up Bank API syncs when a token is configured "
        "(0 disables; default: 300)",
    )
    parser.add_argument(
        "--up-account-id",
        default="up",
        help="Account ID used for Up Bank API transactions (default: up)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        account_folders = load_account_folders(args.account_folders)
    except ValueError as exc:
        parser.error(str(exc))
    settings = LocalSettings(
        data_dir=args.data_dir.resolve(),
        household_id=args.household_id.strip().lower(),
        default_currency=args.currency.strip().upper(),
        account_folders=account_folders,
    )
    from scripts.database_lock import DatabaseBusyError
    from scripts.database_sync import DatabaseSyncError

    try:
        pipeline = LocalIngestionPipeline(settings)
    except (DatabaseBusyError, DatabaseSyncError, OSError, ValueError) as exc:
        logger.error("Database sync needs attention: %s", exc)
        return 2

    if args.once:
        logger.info("Run summary: %s", pipeline.run_once())
        return 0

    up_interval = max(0, args.up_sync_interval)
    logger.info("Watching %s every %d second(s)", settings.accounts_dir, args.interval)
    next_up_sync = 0.0
    try:
        while True:
            if up_interval and time.monotonic() >= next_up_sync:
                next_up_sync = time.monotonic() + up_interval
                _sync_up_if_configured(settings, args.up_account_id)
            try:
                summary = pipeline.run_once()
            except (DatabaseBusyError, DatabaseSyncError, OSError, ValueError) as exc:
                logger.error("Database sync needs attention: %s", exc)
                return 2
            if any(
                summary[key]
                for key in ("seen", "removed", "manual_added", "manual_invalid", "errors")
            ):
                logger.info("Run summary: %s", summary)
            time.sleep(max(1, args.interval))
    except KeyboardInterrupt:
        logger.info("Watcher stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
