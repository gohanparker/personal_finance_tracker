from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import shutil
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from scripts.ingestion_models import FileParseError, ParsedTransaction
from scripts.ingestion_parsers import parse_file
from scripts.transaction_categories import (
    CategoryMatcher,
    ensure_category_rules_file,
    load_category_matcher,
)


logger = logging.getLogger("finance-local-ingestion")


@dataclass(frozen=True)
class LocalSettings:
    data_dir: Path
    household_id: str = "home"
    default_currency: str = "AUD"
    max_file_size_mb: int = 25

    @property
    def inbox_dir(self) -> Path:
        return self.data_dir / "Inbox"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "Processed"

    @property
    def review_dir(self) -> Path:
        return self.data_dir / "Needs Review"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "finance.duckdb"

    @property
    def category_rules_path(self) -> Path:
        return self.data_dir / "category_rules.json"

    def ensure_directories(self) -> None:
        for directory in (self.data_dir, self.inbox_dir, self.processed_dir, self.review_dir):
            directory.mkdir(parents=True, exist_ok=True)
        ensure_category_rules_file(self.category_rules_path)


class LocalDatabase:
    def __init__(self, settings: LocalSettings):
        self.settings = settings

    def bootstrap(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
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

                CREATE TABLE IF NOT EXISTS transaction_category_assignments (
                  transaction_id VARCHAR PRIMARY KEY,
                  category_id VARCHAR NOT NULL,
                  rule_name VARCHAR NOT NULL,
                  updated_at TIMESTAMPTZ NOT NULL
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
                    NULLIF(transactions.category_input, ''),
                    transaction_category_assignments.category_id,
                    'uncategorized'
                  ) AS category_id
                FROM transactions
                LEFT JOIN transaction_category_assignments USING (transaction_id);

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
                FROM inbox_files;
                """
            )

    def file_is_unchanged(self, source_file: Path, file_sha256: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM inbox_files
                WHERE household_id = ? AND source_path = ? AND file_sha256 = ?
                LIMIT 1
                """,
                [self.settings.household_id, str(source_file.resolve()), file_sha256],
            ).fetchone()
        return row is not None

    def current_files(self) -> dict[str, dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT source_path, file_name, file_size_bytes, file_sha256, status,
                       parser, transaction_count, error_code, error_message,
                       source_modified_at
                FROM inbox_files
                WHERE household_id = ?
                """,
                [self.settings.household_id],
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
                    FROM inbox_files
                    WHERE household_id = ? AND file_sha256 = ? AND status = 'processed'
                    LIMIT 1
                    """,
                    [self.settings.household_id, file_sha256],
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
            FROM inbox_files
            WHERE household_id = ? AND source_path = ?
            """,
            [self.settings.household_id, source_path],
        ).fetchone()
        if state is None:
            return

        file_sha256, status = state
        if status == "processed":
            replacement = connection.execute(
                """
                SELECT source_path
                FROM inbox_files
                WHERE household_id = ? AND file_sha256 = ? AND status = 'duplicate'
                  AND source_path <> ?
                ORDER BY source_path
                LIMIT 1
                """,
                [self.settings.household_id, file_sha256, source_path],
            ).fetchone()
            old_uri = Path(source_path).resolve().as_uri()
            if replacement:
                replacement_path = replacement[0]
                replacement_uri = Path(replacement_path).resolve().as_uri()
                connection.execute(
                    "UPDATE transactions SET source_file_uri = ? WHERE source_file_uri = ?",
                    [replacement_uri, old_uri],
                )
                connection.execute(
                    """
                    UPDATE inbox_files
                    SET status = 'processed', synced_at = ?
                    WHERE household_id = ? AND source_path = ?
                    """,
                    [datetime.now(timezone.utc), self.settings.household_id, replacement_path],
                )
            else:
                connection.execute(
                    "DELETE FROM transactions WHERE source_file_uri = ?",
                    [old_uri],
                )

        connection.execute(
            "DELETE FROM inbox_files WHERE household_id = ? AND source_path = ?",
            [self.settings.household_id, source_path],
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
            INSERT OR REPLACE INTO inbox_files VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                self.settings.household_id,
                str(source_file.resolve()),
                _inbox_relative_name(source_file, self.settings.inbox_dir),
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
            file_name=_inbox_relative_name(source_file, self.settings.inbox_dir),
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

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.settings.database_path))


class LocalIngestionPipeline:
    def __init__(self, settings: LocalSettings):
        self.settings = settings
        self.settings.ensure_directories()
        self._restore_legacy_files()
        self.database = LocalDatabase(settings)
        self.database.bootstrap()

    def _restore_legacy_files(self) -> None:
        for legacy_dir in (self.settings.processed_dir, self.settings.review_dir):
            for source_file in legacy_dir.iterdir():
                if source_file.is_file():
                    restored = _safe_move(source_file, self.settings.inbox_dir)
                    logger.info("Restored legacy file to Inbox: %s", restored.name)

    def run_once(self) -> dict[str, int]:
        summary = {
            "seen": 0,
            "processed": 0,
            "duplicate": 0,
            "needs_review": 0,
            "unchanged": 0,
            "removed": 0,
            "recategorized": 0,
            "errors": 0,
            "sheets_exported": 0,
            "sheets_export_errors": 0,
        }
        files = sorted(
            (path for path in self.settings.inbox_dir.rglob("*") if path.is_file()),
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
                    "Transient failure processing %s; leaving it in Inbox",
                    _inbox_relative_name(source_file, self.settings.inbox_dir),
                )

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
        return summary

    def _process(self, source_file: Path) -> str:
        started_at = datetime.now(timezone.utc)
        content = source_file.read_bytes()
        file_sha256 = hashlib.sha256(content).hexdigest()
        if self.database.file_is_unchanged(source_file, file_sha256):
            return "unchanged"

        try:
            account_id = _account_id_from_folder(source_file, self.settings.inbox_dir)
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
            _inbox_relative_name(source_file, self.settings.inbox_dir),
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
            "Needs Review (kept in Inbox): %s (%s)",
            _inbox_relative_name(source_file, self.settings.inbox_dir),
            error_message,
        )
        return "needs_review"


def _inbox_relative_name(source_file: Path, inbox_dir: Path) -> str:
    return source_file.resolve().relative_to(inbox_dir.resolve()).as_posix()


def _account_id_from_folder(source_file: Path, inbox_dir: Path) -> str:
    relative_path = source_file.resolve().relative_to(inbox_dir.resolve())
    if len(relative_path.parts) < 2:
        raise FileParseError(
            "missing_account_folder",
            "Place the file inside Inbox/<account_id>/ so its account is unambiguous",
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
    return Path(__file__).resolve().parents[1] / "local_data"


def main() -> int:
    parser = argparse.ArgumentParser(description="Watch a local folder for finance CSV/PDF files")
    parser.add_argument("--data-dir", type=Path, default=_default_data_dir())
    parser.add_argument("--household-id", default="home")
    parser.add_argument("--currency", default="AUD")
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = LocalSettings(
        data_dir=args.data_dir.resolve(),
        household_id=args.household_id.strip().lower(),
        default_currency=args.currency.strip().upper(),
    )
    pipeline = LocalIngestionPipeline(settings)

    if args.once:
        logger.info("Run summary: %s", pipeline.run_once())
        return 0

    logger.info("Watching %s every %d second(s)", settings.inbox_dir, args.interval)
    try:
        while True:
            summary = pipeline.run_once()
            if summary["seen"] or summary["removed"]:
                logger.info("Run summary: %s", summary)
            time.sleep(max(1, args.interval))
    except KeyboardInterrupt:
        logger.info("Watcher stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
