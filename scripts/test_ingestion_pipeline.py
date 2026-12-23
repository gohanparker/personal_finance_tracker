from __future__ import annotations

import unittest

from scripts.ingestion_config import Settings
from scripts.ingestion_pipeline import IngestionPipeline


class FakeDrive:
    def __init__(self, files, content=b"Date,Description,Amount\n01/08/2026,Coffee,-5.50\n"):
        self.files = files
        self.content = content
        self.moves = []

    def list_inbox_files(self):
        return self.files

    def download(self, _file_id):
        return self.content

    def move(self, file, destination):
        self.moves.append((file["id"], destination))


class FakeRepository:
    def __init__(self, duplicate=False):
        self.duplicate = duplicate
        self.loaded = []
        self.events = []

    def content_was_processed(self, _file_sha256):
        return self.duplicate

    def load_transactions(self, transactions, file, file_sha256, parser_name):
        self.loaded.append((transactions, file, file_sha256, parser_name))

    def record_file_event(self, file, status, started_at, **kwargs):
        self.events.append((file["id"], status, kwargs))


def settings():
    return Settings(
        project_id="finance-test",
        bq_location="australia-southeast1",
        household_id="home",
        default_account_id="everyday",
        default_currency="AUD",
        inbox_folder_id="inbox",
        processed_folder_id="processed",
        review_folder_id="review",
        max_files_per_run=20,
        max_file_size_mb=25,
    )


def drive_file(name="statement.csv", mime_type="text/csv"):
    return {
        "id": "file-1",
        "name": name,
        "mimeType": mime_type,
        "size": "64",
        "createdTime": "2026-08-06T00:00:00Z",
        "parents": ["inbox"],
    }


class PipelineTests(unittest.TestCase):
    def test_success_is_loaded_and_moved(self):
        drive = FakeDrive([drive_file()])
        repository = FakeRepository()

        result = IngestionPipeline(settings(), drive, repository).run()

        self.assertEqual(1, result["processed"])
        self.assertEqual(1, result["transactions"])
        self.assertEqual([("file-1", "processed")], drive.moves)
        self.assertEqual("processed", repository.events[0][1])

    def test_duplicate_is_not_loaded(self):
        drive = FakeDrive([drive_file()])
        repository = FakeRepository(duplicate=True)

        result = IngestionPipeline(settings(), drive, repository).run()

        self.assertEqual(1, result["duplicate"])
        self.assertEqual([], repository.loaded)
        self.assertEqual([("file-1", "processed")], drive.moves)

    def test_unsupported_file_moves_to_review(self):
        drive = FakeDrive([drive_file("notes.docx", "application/docx")], b"not a statement")
        repository = FakeRepository()

        result = IngestionPipeline(settings(), drive, repository).run()

        self.assertEqual(1, result["needs_review"])
        self.assertEqual([("file-1", "review")], drive.moves)
        self.assertEqual("unsupported_file_type", repository.events[0][2]["error_code"])


if __name__ == "__main__":
    unittest.main()

