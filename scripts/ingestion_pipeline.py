from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .ingestion_clients import BigQueryRepository, DriveClient, sha256_hex
from .ingestion_config import Settings
from .ingestion_models import FileParseError
from .ingestion_parsers import parse_file


logger = logging.getLogger(__name__)


class IngestionPipeline:
    def __init__(
        self,
        settings: Settings,
        drive: DriveClient | None = None,
        repository: BigQueryRepository | None = None,
    ):
        self._settings = settings
        self._drive = drive or DriveClient(settings)
        self._repository = repository or BigQueryRepository(settings)

    def run(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "seen": 0,
            "processed": 0,
            "duplicate": 0,
            "needs_review": 0,
            "transactions": 0,
        }
        for file in self._drive.list_inbox_files():
            summary["seen"] += 1
            result = self._process_file(file)
            summary[result["status"]] += 1
            summary["transactions"] += result.get("transactions", 0)
        return summary

    def _process_file(self, file: dict[str, Any]) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        size = int(file.get("size", 0))
        if size > self._settings.max_file_size_mb * 1024 * 1024:
            return self._reject(
                file,
                started_at,
                "file_too_large",
                f"File exceeds {self._settings.max_file_size_mb} MB",
            )

        try:
            content = self._drive.download(file["id"])
            file_sha256 = sha256_hex(content)
            if self._repository.content_was_processed(file_sha256):
                self._repository.record_file_event(
                    file,
                    status="duplicate",
                    started_at=started_at,
                    file_sha256=file_sha256,
                )
                self._drive.move(file, self._settings.processed_folder_id)
                logger.info("Moved duplicate file %s to Processed", file["name"])
                return {"status": "duplicate", "transactions": 0}

            result = parse_file(
                file["name"],
                file.get("mimeType", ""),
                content,
                self._settings.default_account_id,
                self._settings.default_currency,
            )
            self._repository.load_transactions(
                result.transactions, file, file_sha256, result.parser_name
            )
            self._repository.record_file_event(
                file,
                status="processed",
                started_at=started_at,
                file_sha256=file_sha256,
                parser_name=result.parser_name,
                transaction_count=len(result.transactions),
            )
            self._drive.move(file, self._settings.processed_folder_id)
            logger.info("Processed %s with %d transactions", file["name"], len(result.transactions))
            return {"status": "processed", "transactions": len(result.transactions)}
        except FileParseError as exc:
            return self._reject(
                file,
                started_at,
                exc.code,
                str(exc),
                locals().get("file_sha256"),
            )

    def _reject(
        self,
        file: dict[str, Any],
        started_at: datetime,
        error_code: str,
        error_message: str,
        file_sha256: str | None = None,
    ) -> dict[str, Any]:
        self._repository.record_file_event(
            file,
            status="needs_review",
            started_at=started_at,
            file_sha256=file_sha256,
            error_code=error_code,
            error_message=error_message,
        )
        self._drive.move(file, self._settings.review_folder_id)
        logger.warning("Moved %s to Needs Review: %s", file["name"], error_message)
        return {"status": "needs_review", "transactions": 0}

