from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scripts.google_drive import (
    FOLDER_MIME_TYPE,
    GoogleDriveError,
    GoogleDriveStorage,
    config_path,
    download_up_snapshot,
    drive_is_configured,
    setup_drive,
    upload_up_snapshot,
)


class FakeHttpError(Exception):
    def __init__(self, status: int, message: str = "request failed"):
        super().__init__(message)
        self.resp = SimpleNamespace(status=status)


class FakeRequest:
    def __init__(self, result=None, error: Exception | None = None):
        self._result = result
        self._error = error

    def execute(self):
        if self._error is not None:
            raise self._error
        return self._result


def _query_matches(item: dict, query: str) -> bool:
    if not query:
        return True
    parent_match = re.search(r"'([^']*)' in parents", query)
    if parent_match and parent_match.group(1) not in item["parents"]:
        return False
    name_match = re.search(r"name = '((?:\\.|[^'])*)'", query)
    if name_match:
        expected = name_match.group(1).replace("\\'", "'").replace("\\\\", "\\")
        if item["name"] != expected:
            return False
    mime_match = re.search(r"mimeType = '([^']*)'", query)
    if mime_match and item["mimeType"] != mime_match.group(1):
        return False
    not_mime_match = re.search(r"mimeType != '([^']*)'", query)
    if not_mime_match and item["mimeType"] == not_mime_match.group(1):
        return False
    if "trashed = false" in query and item.get("trashed"):
        return False
    return True


class FakeFilesResource:
    def __init__(self):
        self.files: dict[str, dict] = {}
        self._counter = 0
        self._clock = 0

    def _next_id(self) -> str:
        self._counter += 1
        return f"id-{self._counter}"

    def _next_time(self) -> str:
        self._clock += 1
        return f"2026-12-30T00:00:{self._clock:02d}Z"

    @staticmethod
    def _metadata(item: dict) -> dict:
        return {
            key: value
            for key, value in item.items()
            if key not in {"content", "appProperties"}
        }

    @staticmethod
    def _media_bytes(media_body) -> bytes | None:
        if media_body is None:
            return None
        return media_body.getbytes(0, media_body.size())

    def get(self, fileId, fields=None, **kwargs):
        item = self.files.get(fileId)
        if item is None:
            return FakeRequest(error=FakeHttpError(404))
        metadata = self._metadata(item)
        if fields and "appProperties" in fields:
            metadata["appProperties"] = dict(item.get("appProperties", {}))
        return FakeRequest(result=metadata)

    def list(self, q=None, spaces=None, fields=None, pageSize=None, **kwargs):
        matches = [
            self._metadata(item)
            for item in self.files.values()
            if _query_matches(item, q or "")
        ]
        return FakeRequest(result={"files": matches[:pageSize or len(matches)]})

    def create(self, body=None, media_body=None, fields=None, **kwargs):
        body = dict(body or {})
        file_id = self._next_id()
        content = self._media_bytes(media_body)
        item = {
            "id": file_id,
            "name": body.get("name", ""),
            "mimeType": body.get("mimeType")
            or ("application/json" if content is not None else "application/octet-stream"),
            "parents": list(body.get("parents") or []),
            "trashed": False,
            "modifiedTime": self._next_time(),
            "appProperties": dict(body.get("appProperties") or {}),
            "content": content or b"",
        }
        self.files[file_id] = item
        return FakeRequest(result=self._metadata(item))

    def update(self, fileId, body=None, media_body=None, fields=None, **kwargs):
        item = self.files.get(fileId)
        if item is None:
            return FakeRequest(error=FakeHttpError(404))
        body = dict(body or {})
        if "name" in body:
            item["name"] = body["name"]
        if "appProperties" in body:
            item["appProperties"] = dict(body["appProperties"])
        content = self._media_bytes(media_body)
        if content is not None:
            item["content"] = content
        item["modifiedTime"] = self._next_time()
        return FakeRequest(result=self._metadata(item))

    def get_media(self, fileId, **kwargs):
        item = self.files.get(fileId)
        if item is None:
            return FakeRequest(error=FakeHttpError(404))
        return FakeRequest(result=item["content"])


class FakeDriveService:
    def __init__(self):
        self.files_resource = FakeFilesResource()

    def files(self):
        return self.files_resource


class BrokenFilesResource:
    def list(self, **kwargs):
        return FakeRequest(error=FakeHttpError(403, "sensitive token detail"))


class BrokenDriveService:
    def files(self):
        return BrokenFilesResource()


def valid_snapshot(description: str = "Woolworths") -> dict:
    return {
        "schema_version": 1,
        "household_id": "home",
        "source_system": "up_api",
        "updated_at": "2026-12-30T00:00:00Z",
        "transactions": [
            {
                "transaction_id": "tx-1",
                "source_record_id": "up-1",
                "transaction_date": "2026-12-29",
                "account_id": "up",
                "description": description,
                "counterparty": None,
                "category_id": "groceries",
                "transaction_type": "expense",
                "amount": "25.50",
                "signed_amount": "-25.50",
                "currency": "AUD",
                "status": "posted",
                "source_system": "up_api",
                "loaded_at": "2026-12-30T00:00:00Z",
            }
        ],
    }


def storage_file_id(service: FakeDriveService, file_name: str) -> str | None:
    matches = [
        item["id"]
        for item in service.files_resource.files.values()
        if item["name"] == file_name and item["mimeType"] != FOLDER_MIME_TYPE
    ]
    if len(matches) != 1:
        return None
    return str(matches[0])


class GoogleDriveStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "finance"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_setup_creates_and_reuses_private_folder(self):
        service = FakeDriveService()

        self.assertFalse(drive_is_configured(self.data_dir))
        config = setup_drive(
            self.data_dir, folder_name="Finance Test", service=service
        )

        self.assertTrue(drive_is_configured(self.data_dir))
        self.assertEqual("Finance Test", config["folder_name"])
        self.assertEqual(
            config,
            json.loads(config_path(self.data_dir).read_text(encoding="utf-8")),
        )
        folders = [
            item
            for item in service.files_resource.files.values()
            if item["mimeType"] == FOLDER_MIME_TYPE
        ]
        self.assertEqual(1, len(folders))
        self.assertEqual(config["folder_id"], folders[0]["id"])

        second = setup_drive(self.data_dir, service=service)

        self.assertEqual(config["folder_id"], second["folder_id"])
        folders = [
            item
            for item in service.files_resource.files.values()
            if item["mimeType"] == FOLDER_MIME_TYPE
        ]
        self.assertEqual(1, len(folders))

    def test_upload_and_download_round_trip_updates_existing_file(self):
        service = FakeDriveService()
        setup_drive(self.data_dir, service=service)
        payload = valid_snapshot()

        first = upload_up_snapshot(self.data_dir, payload, service=service)

        self.assertTrue(first.created)
        config = json.loads(config_path(self.data_dir).read_text(encoding="utf-8"))
        self.assertEqual(first.file_id, config["up_file_id"])
        self.assertEqual(
            first.sha256,
            hashlib.sha256(
                service.files_resource.files[first.file_id]["content"]
            ).hexdigest(),
        )
        self.assertEqual(payload, download_up_snapshot(self.data_dir, service=service))

        updated = valid_snapshot("Coles")
        second = upload_up_snapshot(self.data_dir, updated, service=service)

        self.assertFalse(second.created)
        self.assertEqual(first.file_id, second.file_id)
        self.assertEqual(updated, download_up_snapshot(self.data_dir, service=service))
        data_files = [
            item
            for item in service.files_resource.files.values()
            if item["mimeType"] != FOLDER_MIME_TYPE
        ]
        self.assertEqual(1, len(data_files))
        self.assertEqual("up_transactions.json", data_files[0]["name"])

    def test_missing_file_returns_none_and_invalid_json_is_rejected(self):
        service = FakeDriveService()
        setup_drive(self.data_dir, service=service)

        self.assertIsNone(download_up_snapshot(self.data_dir, service=service))

        config = json.loads(config_path(self.data_dir).read_text(encoding="utf-8"))
        storage = GoogleDriveStorage(service)
        uploaded = storage.upload_json(
            config["folder_id"],
            "up_transactions.json",
            {
                "schema_version": 1,
                "household_id": "home",
                "source_system": "up_api",
                "transactions": "not-a-list",
            },
        )
        config["up_file_id"] = uploaded.file_id
        config_path(self.data_dir).write_text(json.dumps(config), encoding="utf-8")

        with self.assertRaises(GoogleDriveError) as context:
            download_up_snapshot(self.data_dir, service=service)
        self.assertIn("invalid transactions", str(context.exception))

    def test_download_stale_file_id_falls_back_to_folder_search(self):
        service = FakeDriveService()
        setup_drive(self.data_dir, service=service)
        payload = valid_snapshot()
        uploaded = upload_up_snapshot(self.data_dir, payload, service=service)
        config = json.loads(config_path(self.data_dir).read_text(encoding="utf-8"))
        config["up_file_id"] = "deleted-file-id"
        config_path(self.data_dir).write_text(json.dumps(config), encoding="utf-8")

        snapshot = download_up_snapshot(self.data_dir, service=service)

        self.assertEqual(payload, snapshot)
        self.assertEqual(
            uploaded.file_id,
            storage_file_id(service, "up_transactions.json"),
        )

    def test_snapshot_validation_rejects_wrong_household_or_source(self):
        service = FakeDriveService()
        setup_drive(self.data_dir, service=service)

        for field, value, expected in (
            ("household_id", "", "missing household_id"),
            ("source_system", "other_source", "not an Up Bank snapshot"),
        ):
            payload = valid_snapshot()
            payload[field] = value
            with self.assertRaises(GoogleDriveError) as context:
                upload_up_snapshot(self.data_dir, payload, service=service)
            self.assertIn(expected, str(context.exception))

    def test_missing_saved_file_id_recreates_or_reuses_folder_file(self):
        service = FakeDriveService()
        setup_drive(self.data_dir, service=service)
        first = upload_up_snapshot(
            self.data_dir, valid_snapshot(), service=service
        )
        config = json.loads(config_path(self.data_dir).read_text(encoding="utf-8"))
        config["up_file_id"] = "deleted-file-id"
        config_path(self.data_dir).write_text(json.dumps(config), encoding="utf-8")

        second = upload_up_snapshot(
            self.data_dir, valid_snapshot("Updated"), service=service
        )

        self.assertFalse(second.created)
        self.assertEqual(first.file_id, second.file_id)
        saved = json.loads(config_path(self.data_dir).read_text(encoding="utf-8"))
        self.assertEqual(first.file_id, saved["up_file_id"])

    def test_api_errors_are_sanitised(self):
        storage = GoogleDriveStorage(BrokenDriveService())

        with self.assertRaises(GoogleDriveError) as context:
            storage.find_or_create_folder("Finance")

        self.assertEqual(403, context.exception.status)
        self.assertIn("HTTP 403", str(context.exception))
        self.assertNotIn("sensitive token detail", str(context.exception))

    def test_download_without_configuration_fails_with_setup_hint(self):
        with self.assertRaises(GoogleDriveError) as context:
            download_up_snapshot(self.data_dir)

        self.assertIn("python -m scripts.google_drive setup", str(context.exception))


if __name__ == "__main__":
    unittest.main()
