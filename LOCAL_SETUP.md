# Free local setup

This version needs no Google Drive, Google Cloud project, billing account, database server, or paid dashboard.

## What runs locally

```text
local_data/
  Inbox/                     Source-of-truth folder
    everyday/                One subfolder per account
      statement-2026-08.csv
    amex_credit_card/
      statement-2026-07.pdf
  finance.duckdb  Dedicated analytical database
```

A lightweight Python process recursively reconciles `Inbox` with DuckDB every 10 seconds. The first folder below `Inbox` becomes the stable account ID: for example, `Inbox/Amex Platinum/statement.pdf` produces `account_id = amex_platinum`. Imported files stay in their account folder. Adding or changing a file updates its transactions, and deleting it removes its transactions. Unsupported or ambiguous files also remain in `Inbox` and appear as `Needs Review` on the dashboard. A Streamlit dashboard is available only on your computer at `http://127.0.0.1:8501`.

Existing files in the legacy `Processed` and `Needs Review` folders are restored to `Inbox` automatically the next time the watcher starts.

## Install

From PowerShell in the repository:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup-local.ps1
```

The setup creates an isolated `.venv-local` Python environment and initializes the folders and database.

## Start and stop

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-local.ps1
```

This starts the folder watcher in the background and opens the dashboard. Stop both managed processes with:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\stop-local.ps1
```

## Daily use

1. Download a bank statement as CSV when possible, or as a text-based PDF.
2. Create one folder under `local_data\Inbox` for each account, if it does not already exist.
3. Drag the file into its account folder, such as `local_data\Inbox\amex_credit_card`.
4. Wait about 10 seconds.
5. Check the dashboard's Imports tab. Keep the file in its account folder while you want its transactions included.

CSV is the most reliable format because banks provide explicit columns. Australian American Express card statements are supported directly. Other PDF layouts use the conservative generic parser, which refuses ambiguous data rather than guessing. Scanned and password-protected PDFs are marked `Needs Review` but remain in `Inbox`.

## Account folders and currency

The first subfolder name under `Inbox` is normalized into the account ID. Spaces, punctuation, and repeated separators become underscores, so `Amex Platinum` becomes `amex_platinum`. Files placed directly in `Inbox` are marked `Needs Review` with `missing_account_folder`. The folder-derived account ID overrides any account column inside a CSV so every file in a folder belongs to the same account.

The default currency is `AUD`. A CSV `Currency` column overrides it. To use another fallback currency, start the watcher manually:

```powershell
.\.venv-local\Scripts\python.exe -m scripts.local_ingestion `
  --currency "AUD"
```

## Automatic categories

Transactions without a category supplied by the source file are categorized from their descriptions. Matching is case-insensitive, and the first matching rule wins. Starter rules cover common groceries, dining, transport, insurance, healthcare, utilities, entertainment, shopping, housing, travel, salary, and fee descriptions. Transfers and unmatched income also receive dedicated fallback categories; unmatched expenses remain `uncategorized`.

The editable rules are stored in `local_data\category_rules.json`. Each rule has a name, a `category_id`, and one or more description keywords. The watcher reloads this file every cycle, so saving a rule change automatically recategorizes existing transactions and refreshes Google Sheets. A category explicitly supplied in a CSV always takes precedence over an inferred category. Statement files are not modified or reparsed when category rules change.

## Backups and privacy

All transaction data and extracted statement content remain on this computer. Back up the entire `local_data` folder periodically. Do not store banking passwords, card CVVs, identity documents, or encryption passwords in the folder.

DuckDB is a dedicated embedded analytical database. If the tracker later outgrows one computer, the canonical schema and deterministic transaction IDs make migration to PostgreSQL or BigQuery straightforward.

## Optional Google Sheets reporting export

The local tracker can publish only its curated reporting tables to a private Google Sheet for use in Looker Studio. Save a Google Desktop OAuth client JSON under `local_data\credentials`, then run:

```powershell
.\.venv-local\Scripts\python.exe -m scripts.sheets_export --setup
```

The first run asks for Google authorization, creates `Personal Finance Dashboard Data`, and exports the current DuckDB snapshot. Later additions, changes, and deletions trigger another export automatically while the watcher is running. PDFs and raw parser payloads remain local.
