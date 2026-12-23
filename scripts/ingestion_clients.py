from __future__ import annotations

import hashlib
import io
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import google.auth
from google.cloud import bigquery
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

from .ingestion_config import Settings
from .ingestion_models import ParsedTransaction


DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"


class DriveClient:
    def __init__(self, settings: Settings):
        credentials, _ = google.auth.default(scopes=[DRIVE_SCOPE])
        self._service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        self._settings = settings

    def list_inbox_files(self) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        page_token: str | None = None
        query = (
            f"'{self._settings.inbox_folder_id}' in parents and trashed = false "
            "and mimeType != 'application/vnd.google-apps.folder'"
        )
        while len(files) < self._settings.max_files_per_run:
            response = (
                self._service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="nextPageToken,files(id,name,mimeType,size,md5Checksum,createdTime,parents)",
                    orderBy="createdTime",
                    pageSize=min(100, self._settings.max_files_per_run - len(files)),
                    pageToken=page_token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            files.extend(response.get("files", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return files[: self._settings.max_files_per_run]

    def download(self, file_id: str) -> bytes:
        request = self._service.files().get_media(fileId=file_id, supportsAllDrives=True)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request, chunksize=1024 * 1024)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buffer.getvalue()

    def move(self, file: dict[str, Any], destination_folder_id: str) -> None:
        current_parents = ",".join(file.get("parents", []))
        self._service.files().update(
            fileId=file["id"],
            addParents=destination_folder_id,
            removeParents=current_parents or None,
            fields="id,parents",
            supportsAllDrives=True,
        ).execute()


class BigQueryRepository:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._client = bigquery.Client(project=settings.project_id, location=settings.bq_location)
        self._transactions_table = f"{settings.project_id}.finance_raw.transactions"
        self._ingestion_table = f"{settings.project_id}.finance_raw.ingestion_files"

    def content_was_processed(self, file_sha256: str) -> bool:
        query = f"""
            SELECT 1
            FROM `{self._ingestion_table}`
            WHERE household_id = @household_id
              AND file_sha256 = @file_sha256
              AND status = 'processed'
            LIMIT 1
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("household_id", "STRING", self._settings.household_id),
                bigquery.ScalarQueryParameter("file_sha256", "STRING", file_sha256),
            ],
            maximum_bytes_billed=10 * 1024 * 1024,
        )
        return next(iter(self._client.query(query, job_config=job_config).result()), None) is not None

    def load_transactions(
        self,
        transactions: list[ParsedTransaction],
        file: dict[str, Any],
        file_sha256: str,
        parser_name: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        source_uri = f"gdrive://{file['id']}/{file['name']}"
        source_system = "google_drive_pdf" if file["name"].lower().endswith(".pdf") else "google_drive_csv"
        rows = []
        for index, transaction in enumerate(transactions, start=1):
            transaction_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"finance-import:{self._settings.household_id}:{transaction.account_id}:"
                    f"{file_sha256}:{transaction.source_record_id}:{index}",
                )
            )
            rows.append(
                {
                    "transaction_id": transaction_id,
                    "household_id": self._settings.household_id,
                    "account_id": transaction.account_id,
                    "transaction_date": transaction.transaction_date.isoformat(),
                    "description": transaction.description,
                    "counterparty": transaction.counterparty,
                    "category_input": transaction.category_input,
                    "transaction_type": transaction.transaction_type,
                    "amount": _numeric(transaction.amount),
                    "currency": transaction.currency,
                    "status": transaction.status,
                    "source_system": source_system,
                    "source_record_id": transaction.source_record_id,
                    "source_file_uri": source_uri,
                    "notes": None,
                    "loaded_at": now,
                    "source_payload": {
                        "drive_file_id": file["id"],
                        "drive_file_name": file["name"],
                        "file_sha256": file_sha256,
                        "parser": parser_name,
                        "record": transaction.raw,
                    },
                }
            )

        job_config = bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            create_disposition=bigquery.CreateDisposition.CREATE_NEVER,
        )
        self._client.load_table_from_json(
            rows, self._transactions_table, job_config=job_config, location=self._settings.bq_location
        ).result()

    def record_file_event(
        self,
        file: dict[str, Any],
        status: str,
        started_at: datetime,
        file_sha256: str | None = None,
        parser_name: str | None = None,
        transaction_count: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        row = {
            "ingestion_id": str(uuid.uuid4()),
            "household_id": self._settings.household_id,
            "drive_file_id": file["id"],
            "file_name": file["name"],
            "mime_type": file.get("mimeType"),
            "file_size_bytes": int(file.get("size", 0)),
            "file_sha256": file_sha256,
            "status": status,
            "parser": parser_name,
            "transaction_count": transaction_count,
            "error_code": error_code,
            "error_message": (error_message or "")[:4000] or None,
            "source_created_at": file.get("createdTime"),
            "started_at": started_at.isoformat(),
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
        job_config = bigquery.LoadJobConfig(
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            create_disposition=bigquery.CreateDisposition.CREATE_NEVER,
        )
        self._client.load_table_from_json(
            [row], self._ingestion_table, job_config=job_config, location=self._settings.bq_location
        ).result()


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _numeric(value: Decimal) -> str:
    return format(value, "f")
