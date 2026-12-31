from __future__ import annotations

import argparse
import json
import logging
from collections import OrderedDict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from scripts.database_lock import open_database
from scripts.local_ingestion import LocalSettings


logger = logging.getLogger("finance-sheets-export")
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SPREADSHEET_TITLE = "Personal Finance Dashboard Data"

EXPORTS = OrderedDict(
    {
        "transactions": """
            SELECT
              transaction_date,
              account_id,
              description,
              counterparty,
              category_id,
              transaction_type,
              amount,
              signed_amount,
              currency,
              source_system
            FROM v_transactions
            ORDER BY transaction_date DESC, loaded_at DESC
        """,
        "monthly_cashflow": """
            SELECT
              household_id,
              transaction_month,
              currency,
              income_amount,
              expense_amount,
              net_cashflow_amount,
              transaction_count
            FROM mart_monthly_cashflow
            ORDER BY transaction_month DESC, currency
        """,
        "category_spend": """
            SELECT
              household_id,
              transaction_month,
              currency,
              category_id,
              expense_amount,
              transaction_count
            FROM mart_category_spend
            ORDER BY transaction_month DESC, expense_amount DESC
        """,
        "ingestion_status": """
            SELECT
              completed_at,
              file_name,
              status,
              parser,
              transaction_count,
              error_code,
              error_message,
              processing_seconds
            FROM mart_ingestion_status
            ORDER BY completed_at DESC, file_name
        """,
    }
)


def read_export_tables(database_path: Path) -> OrderedDict[str, list[list[Any]]]:
    tables: OrderedDict[str, list[list[Any]]] = OrderedDict()
    with open_database(database_path, read_only=True) as connection:
        for title, query in EXPORTS.items():
            cursor = connection.execute(query)
            headers = [column[0] for column in cursor.description]
            rows = [[_sheet_value(value) for value in row] for row in cursor.fetchall()]
            tables[title] = [headers, *rows]

    tables["sync_metadata"] = [
        ["key", "value"],
        ["last_synced_at", datetime.now(timezone.utc).isoformat()],
        ["schema_version", "1"],
        ["source", "local_duckdb"],
        *[
            [f"{title}_rows", len(values) - 1]
            for title, values in tables.items()
            if title != "sync_metadata"
        ],
    ]
    return tables


def setup_and_export(
    data_dir: Path, spreadsheet_id: str | None = None, open_browser: bool = True
) -> str:
    credentials = _load_credentials(
        data_dir, allow_interactive=True, open_browser=open_browser
    )
    service = _build_service(credentials)
    if spreadsheet_id:
        _ensure_worksheets(service, spreadsheet_id)
    else:
        spreadsheet_id = _create_spreadsheet(service)
    _write_config(data_dir, spreadsheet_id)
    export_to_sheets(data_dir, service=service)
    return spreadsheet_id


def export_to_sheets(data_dir: Path, service: Any | None = None) -> str:
    config = _read_config(data_dir)
    spreadsheet_id = str(config["spreadsheet_id"])
    if service is None:
        credentials = _load_credentials(data_dir, allow_interactive=False)
        service = _build_service(credentials)

    _ensure_worksheets(service, spreadsheet_id)
    tables = read_export_tables(LocalSettings(data_dir=data_dir).database_path)
    values_api = service.spreadsheets().values()
    for title, values in tables.items():
        values_api.clear(
            spreadsheetId=spreadsheet_id,
            range=f"'{title}'",
            body={},
        ).execute()
        values_api.update(
            spreadsheetId=spreadsheet_id,
            range=f"'{title}'!A1",
            valueInputOption="USER_ENTERED",
            body={"majorDimension": "ROWS", "values": values},
        ).execute()

    logger.info(
        "Exported %s",
        ", ".join(f"{title}={len(values) - 1}" for title, values in tables.items()),
    )
    return spreadsheet_id


def export_if_configured(data_dir: Path) -> bool:
    if not _config_path(data_dir).exists() or not _token_path(data_dir).exists():
        return False
    export_to_sheets(data_dir)
    return True


def _load_credentials(
    data_dir: Path, allow_interactive: bool, open_browser: bool = True
):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_path = _token_path(data_dir)
    credentials = None
    if token_path.exists():
        credentials = Credentials.from_authorized_user_file(str(token_path), [SHEETS_SCOPE])

    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    elif not credentials or not credentials.valid:
        if not allow_interactive:
            raise RuntimeError(
                "Google Sheets authorization is missing or expired. "
                "Run: python -m scripts.sheets_export --setup"
            )
        from google_auth_oauthlib.flow import InstalledAppFlow

        client_path = _find_client_path(data_dir)
        flow = InstalledAppFlow.from_client_secrets_file(str(client_path), [SHEETS_SCOPE])
        authorization_prompt = None
        if not open_browser:
            authorization_prompt = _AuthorizationPrompt(
                data_dir / "credentials" / "google-authorization-url.txt"
            )
        credentials = flow.run_local_server(
            port=0,
            access_type="offline",
            prompt="consent",
            open_browser=open_browser,
            authorization_prompt_message=authorization_prompt,
        )

    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    return credentials


def _build_service(credentials):
    from googleapiclient.discovery import build

    return build("sheets", "v4", credentials=credentials, cache_discovery=False)


def _create_spreadsheet(service: Any) -> str:
    response = (
        service.spreadsheets()
        .create(
            body={
                "properties": {"title": SPREADSHEET_TITLE},
                "sheets": [
                    {"properties": {"title": title, "gridProperties": {"frozenRowCount": 1}}}
                    for title in [*EXPORTS, "sync_metadata"]
                ],
            },
            fields="spreadsheetId",
        )
        .execute()
    )
    return str(response["spreadsheetId"])


def _ensure_worksheets(service: Any, spreadsheet_id: str) -> None:
    response = (
        service.spreadsheets()
        .get(spreadsheetId=spreadsheet_id, fields="sheets.properties(title)")
        .execute()
    )
    existing = {sheet["properties"]["title"] for sheet in response.get("sheets", [])}
    missing = [title for title in [*EXPORTS, "sync_metadata"] if title not in existing]
    if missing:
        service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={
                "requests": [
                    {
                        "addSheet": {
                            "properties": {
                                "title": title,
                                "gridProperties": {"frozenRowCount": 1},
                            }
                        }
                    }
                    for title in missing
                ]
            },
        ).execute()


def _find_client_path(data_dir: Path) -> Path:
    credential_dir = data_dir / "credentials"
    candidates = sorted(credential_dir.glob("google-oauth-client.json*"))
    if not candidates:
        raise FileNotFoundError(
            f"OAuth client JSON not found in {credential_dir}. "
            "Save it as google-oauth-client.json."
        )
    return candidates[0]


def _write_config(data_dir: Path, spreadsheet_id: str) -> None:
    _config_path(data_dir).write_text(
        json.dumps(
            {
                "spreadsheet_id": spreadsheet_id,
                "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit",
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def _read_config(data_dir: Path) -> dict[str, Any]:
    return json.loads(_config_path(data_dir).read_text(encoding="utf-8"))


def _config_path(data_dir: Path) -> Path:
    return data_dir / "google-sheets-export.json"


def _token_path(data_dir: Path) -> Path:
    return data_dir / "credentials" / "google-sheets-token.json"


def _sheet_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


class _AuthorizationPrompt:
    def __init__(self, path: Path):
        self.path = path

    def format(self, **kwargs: Any) -> str:
        url = str(kwargs["url"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(url, encoding="utf-8")
        return f"Open this URL to authorize Google Sheets access: {url}"


def _default_data_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "local_data"


def main() -> int:
    parser = argparse.ArgumentParser(description="Export local finance marts to Google Sheets")
    parser.add_argument("--data-dir", type=Path, default=_default_data_dir())
    parser.add_argument("--setup", action="store_true", help="Authorize and create the Sheet")
    parser.add_argument("--spreadsheet-id", help="Use an existing Google Sheet during setup")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the Google authorization URL instead of opening it automatically",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    data_dir = args.data_dir.resolve()
    if args.setup:
        spreadsheet_id = setup_and_export(
            data_dir, args.spreadsheet_id, open_browser=not args.no_browser
        )
    else:
        spreadsheet_id = export_to_sheets(data_dir)
    print(f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
