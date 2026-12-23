from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    project_id: str
    bq_location: str
    household_id: str
    default_account_id: str
    default_currency: str
    inbox_folder_id: str
    processed_folder_id: str
    review_folder_id: str
    max_files_per_run: int
    max_file_size_mb: int

    @classmethod
    def from_env(cls) -> "Settings":
        required = {
            "GCP_PROJECT_ID": os.getenv("GCP_PROJECT_ID", "").strip(),
            "DRIVE_INBOX_FOLDER_ID": os.getenv("DRIVE_INBOX_FOLDER_ID", "").strip(),
            "DRIVE_PROCESSED_FOLDER_ID": os.getenv("DRIVE_PROCESSED_FOLDER_ID", "").strip(),
            "DRIVE_REVIEW_FOLDER_ID": os.getenv("DRIVE_REVIEW_FOLDER_ID", "").strip(),
        }
        missing = [key for key, value in required.items() if not value]
        if missing:
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

        return cls(
            project_id=required["GCP_PROJECT_ID"],
            bq_location=os.getenv("BQ_LOCATION", "australia-southeast1").strip(),
            household_id=os.getenv("HOUSEHOLD_ID", "home").strip().lower(),
            default_account_id=os.getenv("DEFAULT_ACCOUNT_ID", "everyday").strip().lower(),
            default_currency=os.getenv("DEFAULT_CURRENCY", "AUD").strip().upper(),
            inbox_folder_id=required["DRIVE_INBOX_FOLDER_ID"],
            processed_folder_id=required["DRIVE_PROCESSED_FOLDER_ID"],
            review_folder_id=required["DRIVE_REVIEW_FOLDER_ID"],
            max_files_per_run=_positive_int("MAX_FILES_PER_RUN", 20),
            max_file_size_mb=_positive_int("MAX_FILE_SIZE_MB", 25),
        )


def _positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value

