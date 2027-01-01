from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

logger = logging.getLogger("finance-google-drive")

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
DEFAULT_FOLDER_NAME = "Personal Finance Tracker"
UP_SNAPSHOT_FILE_NAME = "up_transactions.json"
UP_SNAPSHOT_SCHEMA_VERSION = 1
CONFIG_FILE_NAME = "google-drive.json"
TOKEN_RELATIVE_PATH = Path("credentials") / "google-drive-token.json"
AUTH_URL_RELATIVE_PATH = Path("credentials") / "google-drive-authorization-url.txt"
FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
APP_PROPERTY_KEY = "app"
APP_PROPERTY_VALUE = "personal-finance-tracker"


class GoogleDriveError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class DriveUploadResult:
    file_id: str
    sha256: str
    modified_time: str | None = None
    created: bool = False


def config_path(data_dir: Path) -> Path:
    return Path(data_dir) / CONFIG_FILE_NAME


def token_path(data_dir: Path) -> Path:
    return Path(data_dir) / TOKEN_RELATIVE_PATH


def drive_is_configured(data_dir: Path) -> bool:
    """Return True when the Drive folder config exists (authorization is checked on use)."""
    return config_path(data_dir).is_file()


def _read_config(data_dir: Path) -> dict[str, Any]:
    path = config_path(data_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise GoogleDriveError(
            "Google Drive is not set up. Run: python -m scripts.google_drive setup"
        ) from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoogleDriveError(
            f"Google Drive configuration in {path} could not be read. Run: "
            "python -m scripts.google_drive setup"
        ) from exc
    if not isinstance(payload, dict):
        raise GoogleDriveError(
            "Google Drive configuration is invalid. Run: python -m scripts.google_drive setup"
        )
    if not isinstance(payload.get("folder_id"), str) or not payload["folder_id"].strip():
        raise GoogleDriveError(
            "Google Drive configuration is missing its folder_id. Run: "
            "python -m scripts.google_drive setup"
        )
    return payload


def _write_config(data_dir: Path, payload: dict[str, Any]) -> None:
    path = config_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    temp = path.with_name(f".{path.name}.{os.urandom(4).hex()}.tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _find_client_path(data_dir: Path) -> Path:
    credential_dir = Path(data_dir) / "credentials"
    candidates = [
        path
        for path in sorted(credential_dir.glob("google-oauth-client.json*"))
        if path.is_file()
    ]
    if not candidates:
        raise GoogleDriveError(
            f"OAuth client JSON not found in {credential_dir}. "
            "Save a Google Desktop OAuth client as google-oauth-client.json."
        )
    return candidates[0]


class _AuthorizationPrompt:
    def __init__(self, path: Path):
        self.path = path

    def format(self, **kwargs: Any) -> str:
        url = str(kwargs["url"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(url, encoding="utf-8")
        return f"Open this URL to authorize Google Drive access: {url}"


def _write_token(data_dir: Path, text: str) -> None:
    path = token_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.urandom(4).hex()}.tmp")
    try:
        if os.name == "posix":
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(temp, 0o600)
        else:
            temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _load_credentials(data_dir: Path, *, allow_interactive: bool, open_browser: bool = True):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    data_dir = Path(data_dir)
    path = token_path(data_dir)
    credentials = None
    token_changed = False
    if path.exists():
        try:
            credentials = Credentials.from_authorized_user_file(
                str(path), [DRIVE_SCOPE]
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise GoogleDriveError(
                "Saved Google Drive authorization could not be read. Run: "
                "python -m scripts.google_drive setup"
            ) from exc
        if credentials.scopes and not credentials.has_scopes([DRIVE_SCOPE]):
            if not allow_interactive:
                raise GoogleDriveError(
                    "Saved Google Drive authorization lacks Drive permission. Run: "
                    "python -m scripts.google_drive setup"
                )
            credentials = None
        elif credentials.expired:
            if credentials.refresh_token:
                try:
                    credentials.refresh(Request())
                    token_changed = True
                except Exception:
                    if not allow_interactive:
                        raise GoogleDriveError(
                            "Google Drive authorization expired and could not be refreshed. "
                            "Run: python -m scripts.google_drive setup"
                        ) from None
                    credentials = None
            else:
                if not allow_interactive:
                    raise GoogleDriveError(
                        "Google Drive authorization expired. Run: "
                        "python -m scripts.google_drive setup"
                    )
                credentials = None

    if credentials is None or not credentials.valid:
        if not allow_interactive:
            raise GoogleDriveError(
                "Google Drive authorization is missing or expired. Run: "
                "python -m scripts.google_drive setup"
            )
        from google_auth_oauthlib.flow import InstalledAppFlow

        client_path = _find_client_path(data_dir)
        flow = InstalledAppFlow.from_client_secrets_file(
            str(client_path), [DRIVE_SCOPE]
        )
        authorization_prompt = None
        if not open_browser:
            authorization_prompt = _AuthorizationPrompt(
                data_dir / AUTH_URL_RELATIVE_PATH
            )
        try:
            credentials = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent",
                open_browser=open_browser,
                authorization_prompt_message=authorization_prompt,
            )
        except Exception as exc:
            raise GoogleDriveError(
                "Google Drive authorization did not complete. Run: "
                "python -m scripts.google_drive setup"
            ) from exc
        token_changed = True

    if token_changed:
        _write_token(data_dir, credentials.to_json())
    return credentials


def build_drive_service(credentials):
    from googleapiclient.discovery import build

    try:
        return build("drive", "v3", credentials=credentials, cache_discovery=False)
    except Exception as exc:
        raise GoogleDriveError("Could not connect to Google Drive.") from exc


def _http_status(exc: BaseException) -> int | None:
    response = getattr(exc, "resp", None)
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    for attribute in ("status_code", "code"):
        value = getattr(exc, attribute, None)
        if isinstance(value, int):
            return value
    return None


def _drive_error(action: str, exc: BaseException) -> GoogleDriveError:
    status = _http_status(exc)
    if status == 403:
        message = (
            f"Google Drive denied permission to {action} (HTTP 403). "
            "Check the OAuth authorization and that the Google Drive API is enabled."
        )
    elif status == 404:
        message = f"Google Drive could not find the item while trying to {action} (HTTP 404)."
    elif status is not None:
        message = f"Google Drive could not {action} (HTTP {status})."
    else:
        message = f"Google Drive could not {action}."
    return GoogleDriveError(message, status=status)


def _escape_query_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _json_media(body: bytes):
    from googleapiclient.http import MediaIoBaseUpload

    return MediaIoBaseUpload(io.BytesIO(body), mimetype="application/json", resumable=False)


def _snapshot_bytes(payload: dict[str, Any]) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _validate_snapshot(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise GoogleDriveError("Google Drive Up data file is not a JSON object.")
    if payload.get("schema_version") != UP_SNAPSHOT_SCHEMA_VERSION:
        raise GoogleDriveError("Google Drive Up data file has an unsupported schema version.")
    household_id = payload.get("household_id")
    if not isinstance(household_id, str) or not household_id.strip():
        raise GoogleDriveError("Google Drive Up data file is missing household_id.")
    if payload.get("source_system") != "up_api":
        raise GoogleDriveError("Google Drive Up data file is not an Up Bank snapshot.")
    transactions = payload.get("transactions")
    if not isinstance(transactions, list) or not all(
        isinstance(item, dict) for item in transactions
    ):
        raise GoogleDriveError("Google Drive Up data file has an invalid transactions list.")
    vendor_overrides = payload.get("vendor_category_overrides")
    if vendor_overrides is not None and (
        not isinstance(vendor_overrides, list)
        or not all(isinstance(item, dict) for item in vendor_overrides)
    ):
        raise GoogleDriveError(
            "Google Drive Up data file has an invalid vendor_category_overrides list."
        )
    return payload


class GoogleDriveStorage:
    """Small wrapper around the Drive v3 files resource used by the tracker."""

    def __init__(self, service: Any):
        self._service = service

    def _execute(self, request: Any, action: str) -> Any:
        try:
            return request.execute()
        except GoogleDriveError:
            raise
        except Exception as exc:
            raise _drive_error(action, exc) from exc

    def _files(self):
        return self._service.files()

    def find_or_create_folder(
        self, name: str, *, existing_id: str | None = None
    ) -> str:
        if existing_id:
            try:
                metadata = self._execute(
                    self._files().get(
                        fileId=existing_id, fields="id,name,mimeType,trashed"
                    ),
                    "check the storage folder",
                )
            except GoogleDriveError as exc:
                if exc.status != 404:
                    raise
            else:
                if (
                    isinstance(metadata, dict)
                    and metadata.get("id")
                    and metadata.get("name") == name
                    and metadata.get("mimeType") == FOLDER_MIME_TYPE
                    and not metadata.get("trashed")
                ):
                    return str(metadata["id"])

        query = (
            f"name = '{_escape_query_value(name)}' and "
            f"mimeType = '{FOLDER_MIME_TYPE}' and trashed = false"
        )
        response = self._execute(
            self._files().list(
                q=query,
                spaces="drive",
                fields="files(id,name,mimeType,trashed)",
                pageSize=10,
            ),
            "list storage folders",
        )
        for item in response.get("files", []) if isinstance(response, dict) else []:
            if (
                isinstance(item, dict)
                and item.get("id")
                and item.get("mimeType") == FOLDER_MIME_TYPE
                and not item.get("trashed")
            ):
                return str(item["id"])

        created = self._execute(
            self._files().create(
                body={
                    "name": name,
                    "mimeType": FOLDER_MIME_TYPE,
                    "appProperties": {APP_PROPERTY_KEY: APP_PROPERTY_VALUE},
                },
                fields="id",
            ),
            "create the storage folder",
        )
        folder_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(folder_id, str) or not folder_id:
            raise GoogleDriveError("Google Drive did not return a folder ID.")
        return folder_id

    def find_file(self, folder_id: str, file_name: str) -> dict[str, Any] | None:
        query = (
            f"'{_escape_query_value(folder_id)}' in parents and "
            f"name = '{_escape_query_value(file_name)}' and trashed = false and "
            f"mimeType != '{FOLDER_MIME_TYPE}'"
        )
        response = self._execute(
            self._files().list(
                q=query,
                spaces="drive",
                fields="files(id,name,mimeType,modifiedTime,size,trashed)",
                pageSize=10,
            ),
            "find the data file",
        )
        for item in response.get("files", []) if isinstance(response, dict) else []:
            if isinstance(item, dict) and item.get("id") and not item.get("trashed"):
                return item
        return None

    def upload_json(
        self,
        folder_id: str,
        file_name: str,
        payload: dict[str, Any],
        *,
        file_id: str | None = None,
    ) -> DriveUploadResult:
        body = _snapshot_bytes(payload)
        sha256 = hashlib.sha256(body).hexdigest()
        metadata_body = {
            "name": file_name,
            "appProperties": {APP_PROPERTY_KEY: APP_PROPERTY_VALUE},
        }

        if file_id:
            try:
                updated = self._execute(
                    self._files().update(
                        fileId=file_id,
                        body=metadata_body,
                        media_body=_json_media(body),
                        fields="id,modifiedTime",
                    ),
                    "update the data file",
                )
            except GoogleDriveError as exc:
                if exc.status != 404:
                    raise
            else:
                return DriveUploadResult(
                    file_id=str(updated.get("id") or file_id),
                    sha256=sha256,
                    modified_time=updated.get("modifiedTime"),
                    created=False,
                )

        existing = self.find_file(folder_id, file_name)
        if existing is not None:
            existing_id = str(existing["id"])
            updated = self._execute(
                self._files().update(
                    fileId=existing_id,
                    body=metadata_body,
                    media_body=_json_media(body),
                    fields="id,modifiedTime",
                ),
                "update the data file",
            )
            return DriveUploadResult(
                file_id=str(updated.get("id") or existing_id),
                sha256=sha256,
                modified_time=updated.get("modifiedTime"),
                created=False,
            )

        created = self._execute(
            self._files().create(
                body={
                    "name": file_name,
                    "parents": [folder_id],
                    "appProperties": {APP_PROPERTY_KEY: APP_PROPERTY_VALUE},
                },
                media_body=_json_media(body),
                fields="id,modifiedTime",
            ),
            "create the data file",
        )
        new_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(new_id, str) or not new_id:
            raise GoogleDriveError("Google Drive did not return a file ID.")
        return DriveUploadResult(
            file_id=new_id,
            sha256=sha256,
            modified_time=created.get("modifiedTime"),
            created=True,
        )

    def download_bytes(self, file_id: str) -> bytes:
        content = self._execute(
            self._files().get_media(fileId=file_id),
            "download the data file",
        )
        if isinstance(content, bytes):
            return content
        if isinstance(content, str):
            return content.encode("utf-8")
        if isinstance(content, bytearray):
            return bytes(content)
        raise GoogleDriveError("Google Drive returned an unexpected download payload.")


def setup_drive(
    data_dir: Path,
    *,
    folder_name: str | None = None,
    open_browser: bool = True,
    service: Any | None = None,
) -> dict[str, Any]:
    data_dir = Path(data_dir)
    if service is None:
        credentials = _load_credentials(
            data_dir, allow_interactive=True, open_browser=open_browser
        )
        service = build_drive_service(credentials)
    storage = GoogleDriveStorage(service)

    existing: dict[str, Any] = {}
    if config_path(data_dir).exists():
        try:
            existing = _read_config(data_dir)
        except GoogleDriveError:
            existing = {}

    requested_name = (
        folder_name.strip()
        if isinstance(folder_name, str) and folder_name.strip()
        else str(existing.get("folder_name") or DEFAULT_FOLDER_NAME)
    ).strip()
    existing_folder_id = (
        str(existing["folder_id"])
        if existing.get("folder_name") == requested_name
        and isinstance(existing.get("folder_id"), str)
        else None
    )
    folder_id = storage.find_or_create_folder(
        requested_name, existing_id=existing_folder_id
    )
    config = dict(existing)
    if config.get("folder_id") and config.get("folder_id") != folder_id:
        config.pop("up_file_id", None)
    config.update(
        {
            "folder_id": folder_id,
            "folder_name": requested_name,
        }
    )
    _write_config(data_dir, config)
    return config


def upload_up_snapshot(
    data_dir: Path,
    payload: dict[str, Any],
    *,
    service: Any | None = None,
) -> DriveUploadResult:
    data_dir = Path(data_dir)
    config = _read_config(data_dir)
    _validate_snapshot(payload)
    if service is None:
        credentials = _load_credentials(data_dir, allow_interactive=False)
        service = build_drive_service(credentials)
    storage = GoogleDriveStorage(service)
    result = storage.upload_json(
        str(config["folder_id"]),
        UP_SNAPSHOT_FILE_NAME,
        payload,
        file_id=(
            str(config["up_file_id"])
            if isinstance(config.get("up_file_id"), str)
            and config["up_file_id"].strip()
            else None
        ),
    )
    if config.get("up_file_id") != result.file_id:
        config["up_file_id"] = result.file_id
        config["up_file_name"] = UP_SNAPSHOT_FILE_NAME
        _write_config(data_dir, config)
    return result


def download_up_snapshot(
    data_dir: Path,
    *,
    service: Any | None = None,
) -> dict[str, Any] | None:
    data_dir = Path(data_dir)
    config = _read_config(data_dir)
    if service is None:
        credentials = _load_credentials(data_dir, allow_interactive=False)
        service = build_drive_service(credentials)
    storage = GoogleDriveStorage(service)
    folder_id = str(config["folder_id"])
    saved_file_id = (
        str(config["up_file_id"])
        if isinstance(config.get("up_file_id"), str)
        and config["up_file_id"].strip()
        else ""
    )
    file_id = saved_file_id
    if not file_id:
        metadata = storage.find_file(folder_id, UP_SNAPSHOT_FILE_NAME)
        if metadata is None:
            return None
        file_id = str(metadata["id"])
    try:
        content = storage.download_bytes(file_id)
    except GoogleDriveError as exc:
        if exc.status != 404 or not saved_file_id:
            if exc.status == 404:
                return None
            raise
        metadata = storage.find_file(folder_id, UP_SNAPSHOT_FILE_NAME)
        if metadata is None:
            return None
        try:
            content = storage.download_bytes(str(metadata["id"]))
        except GoogleDriveError as retry_exc:
            if retry_exc.status == 404:
                return None
            raise
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoogleDriveError(
            "Google Drive Up data file is not valid JSON."
        ) from exc
    return _validate_snapshot(payload)


def _default_data_dir() -> Path:
    return REPO_ROOT / "local_data"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Store Up Bank data snapshots in Google Drive for the dashboard"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    setup_parser = subparsers.add_parser(
        "setup",
        help="Authorize Google Drive and create the private tracker folder",
    )
    setup_parser.add_argument("--data-dir", type=Path, default=_default_data_dir())
    setup_parser.add_argument(
        "--folder-name",
        default=DEFAULT_FOLDER_NAME,
        help=f"Drive folder name (default: {DEFAULT_FOLDER_NAME})",
    )
    setup_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Write the Google authorization URL instead of opening a browser",
    )

    for name, help_text in (
        ("status", "Check the Google Drive folder and Up snapshot"),
        ("push-up", "Upload current local Up transactions to Google Drive"),
        ("pull-up", "Download and validate the Up snapshot from Google Drive"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        command.add_argument("--data-dir", type=Path, default=_default_data_dir())
        if name == "push-up":
            command.add_argument("--household-id", default="home")

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    data_dir = args.data_dir.expanduser().resolve()
    try:
        if args.command == "setup":
            config = setup_drive(
                data_dir,
                folder_name=args.folder_name,
                open_browser=not args.no_browser,
            )
            print(
                f"Google Drive ready in folder {config['folder_name']!r} "
                f"(folder_id={config['folder_id']})"
            )
            print(f"Configuration saved to {config_path(data_dir)}")
            return 0

        if args.command == "status":
            if not drive_is_configured(data_dir):
                print(
                    "Google Drive is not set up. Run: python -m scripts.google_drive setup",
                    file=sys.stderr,
                )
                return 1
            config = _read_config(data_dir)
            snapshot = download_up_snapshot(data_dir)
            if snapshot is None:
                print(
                    f"Google Drive folder {config.get('folder_name')!r} is ready, but no "
                    f"{UP_SNAPSHOT_FILE_NAME} file exists yet."
                )
                return 0
            updated_at = snapshot.get("updated_at") or "unknown time"
            print(
                f"Google Drive Up snapshot: {len(snapshot['transactions'])} transaction(s), "
                f"updated {updated_at}"
            )
            return 0

        if args.command == "push-up":
            from scripts import up_bank
            from scripts.local_ingestion import LocalSettings

            settings = LocalSettings(
                data_dir=data_dir,
                household_id=args.household_id.strip().lower(),
            )
            if not settings.database_path.exists():
                print(
                    f"Local database not found: {settings.database_path}",
                    file=sys.stderr,
                )
                return 1
            result = up_bank.sync_up_snapshot_to_drive(settings, force=True)
            up_bank.record_drive_sync_state(settings.data_dir, result)
            print(
                f"Uploaded Up snapshot to Google Drive: {result['file_id']} "
                f"(sha256={result['sha256'][:12]})"
            )
            return 0

        if args.command == "pull-up":
            snapshot = download_up_snapshot(data_dir)
            if snapshot is None:
                print(
                    f"No {UP_SNAPSHOT_FILE_NAME} file exists in Google Drive yet.",
                    file=sys.stderr,
                )
                return 1
            updated_at = snapshot.get("updated_at") or "unknown time"
            print(
                f"Google Drive Up snapshot is valid: {len(snapshot['transactions'])} "
                f"transaction(s), updated {updated_at}"
            )
            print("First transaction:" if snapshot["transactions"] else "No transactions.")
            if snapshot["transactions"]:
                print(json.dumps(snapshot["transactions"][0], indent=2, sort_keys=True))
            return 0
    except GoogleDriveError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
