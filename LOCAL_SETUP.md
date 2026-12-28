# Free local setup

This version needs no Google Drive, Google Cloud project, billing account, database server, or paid dashboard.

## What runs locally

```text
account_folders.json         Tracked skeleton listing account folder names
local_data/                  Private local data (gitignored)
  accounts/                  Source-of-truth folder
    everyday/                One subfolder per account
      statement-2026-08.csv
    amex_credit_card/
      statement-2026-07.pdf
  manual_entries/            Queue of phone-entered transactions (drained by the watcher)
  finance.duckdb  Dedicated analytical database
  account.json              Local username + hashed PIN (dashboard and Android app)
  mobile_sessions.json       Hashed 30-day app sessions (survive desktop restarts)
```

Only the folder-name skeleton `account_folders.json` is tracked in Git. Adding an account in the dashboard's **Accounts** tab creates its folder under `local_data/accounts/` and records it in `account_folders.json`. Setup, the watcher, and the phone API also create any missing folders listed there and never delete or overwrite existing folders or files. The folders and statements themselves stay inside the gitignored `local_data/` folder.

A lightweight Python process recursively reconciles `accounts` with DuckDB every 10 seconds. The first folder below `accounts` becomes the stable account ID: for example, `accounts/Amex Platinum/statement.pdf` produces `account_id = amex_platinum`. Imported files stay in their account folder. Adding or changing a file updates its transactions, and deleting it removes its transactions. Unsupported or ambiguous files also remain in `accounts` and appear as `Needs Review` on the dashboard. A Streamlit dashboard is available only on your computer at `http://127.0.0.1:8501`. Its sidebar filters by account, currency, and transaction dates, with quick rolling ranges **Last week** (7 days), **Last month** (30 days), and **Last quarter** (90 days) ending today, plus **All dates** and a custom date picker. The same quick ranges are available on the Android dashboard.

For the optional native Android app, the start script also runs a local JSON API on port `8502`. The phone saves new transactions and statement uploads while offline, then sends them to the desktop when reachable; the API queues them as files in `local_data/manual_entries` or `local_data/accounts/<account>`, and the same watcher imports them. See [MOBILE_APP.md](MOBILE_APP.md) for setup, sync details, and APK build/install instructions.

Existing files in the legacy `Processed` and `Needs Review` folders are restored to `accounts` automatically the next time the watcher starts. A legacy `Inbox` folder is renamed (or merged) into `accounts` automatically.

## Install

Requires Python 3.11 or newer. From the repository root:

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup-local.ps1
```

Linux/macOS (bash):

```bash
./scripts/setup-local.sh
```

Set `PYTHON_COMMAND` (for example `PYTHON_COMMAND=python3.14 ./scripts/setup-local.sh`) if `python3` is not the interpreter you want.

The setup creates an isolated `.venv-local` Python environment, initializes the folders and database, and creates the account folders listed in `account_folders.json`.

## Start and stop

Windows, Linux, and macOS (one cross-platform Python launcher):

```bash
# Any OS with Python 3.11+ (the services themselves run from .venv-local)
python scripts/start_local.py            # add --no-browser to skip opening the dashboard
```

On Windows you can also double-click `startup\start-local.bat`. It opens a console window running the same launcher; closing that window or pressing Ctrl+C stops the stack.

```powershell
# Windows PowerShell wrapper
powershell -ExecutionPolicy Bypass -File .\startup\start-local.ps1      # add -NoBrowser to skip opening the dashboard
powershell -ExecutionPolicy Bypass -File .\startup\stop-local.ps1
```

```bash
# Linux/macOS bash wrapper
./startup/start-local.sh            # add --no-browser to skip opening the dashboard
./startup/stop-local.sh
```

The wrappers in `startup/` delegate to `scripts/start_local.py` (stdlib-only). The launcher runs the folder watcher, Streamlit dashboard, and phone API as child processes **in this same terminal window**, so pressing **Ctrl+C** or **closing the terminal kills all three services**. It logs to `local_data/logs/watcher.log`, `local_data/logs/dashboard.log`, and `local_data/logs/api.log` on all platforms, records process PIDs in `local_data/local-processes.json`, opens the dashboard unless `--no-browser`/`-NoBrowser` is given, and binds the phone API to port `8502` by default (override with `FINANCE_API_HOST`/`FINANCE_API_PORT`). Windows also uses a best-effort Job Object so closing the launcher kills the whole service tree; `startup/stop-local.ps1`/`startup/stop-local.sh` remains available to stop the stack from another terminal.

On first start, open the dashboard (`http://127.0.0.1:8501`) or the Android app and create your local account: one username and a 4–12 digit PIN. The dashboard and the Android app share the same account, so you can create it in either one and log in with the same username and PIN in the other. Only a salted PBKDF2 hash of the PIN is stored in `local_data/account.json` (mode `0600`), and `POST /api/register` is only open while no account exists. Forgot the PIN? Delete `local_data/account.json` and create a new account; your transaction data is unchanged (the Android app must then sign in again).

On home Wi-Fi the Android app finds the desktop automatically over UDP port `8502`; for Tailscale or blocked networks, enter the desktop address (`http://<laptop-ip>:8502`) in the app. See [MOBILE_APP.md](MOBILE_APP.md) for connecting the phone, the account details, and APK build instructions.

## Daily use

1. Download a bank statement as CSV when possible, or as a text-based PDF.
2. Use the account folder under `local_data/accounts`. To add another account, open the dashboard's **Accounts** tab and enter its name; the folder is created and recorded in `account_folders.json`. You can also add a folder name to `account_folders.json` directly and restart, or create a folder under `local_data/accounts`.
3. Drag the file into its account folder, such as `local_data/accounts/amex_credit_card`.
4. Wait about 10 seconds.
5. Check the dashboard's Imports tab. Keep the file in its account folder while you want its transactions included.

CSV is the most reliable format because banks provide explicit columns. Australian American Express card statements are supported directly. Other PDF layouts use the conservative generic parser, which refuses ambiguous data rather than guessing. Scanned and password-protected PDFs are marked `Needs Review` but remain in `accounts`.

## Account folders and currency

The tracked `account_folders.json` file lists the account folders. Add accounts from the dashboard's **Accounts** tab: enter a name such as `Amex Platinum`, and the dashboard converts it to the account ID `amex_platinum`, creates `local_data/accounts/amex_platinum/`, and writes it to `account_folders.json`. Existing entries are not duplicated. Folder names may contain letters, numbers, spaces, underscores, or hyphens. Any missing folder in the list is recreated the next time setup, the watcher, or the phone API starts; remove a name from the list if you do not want it recreated. Existing folders and statements are never deleted or overwritten.

The first subfolder name under `accounts` is normalized into the account ID. Spaces, punctuation, and repeated separators become underscores, so `Amex Platinum` becomes `amex_platinum`. Files placed directly in `accounts` are marked `Needs Review` with `missing_account_folder`. The folder-derived account ID overrides any account column inside a CSV so every file in a folder belongs to the same account.

The default currency is `AUD`. A CSV `Currency` column overrides it. To use another fallback currency, start the watcher manually:

```powershell
.\.venv-local\Scripts\python.exe -m scripts.local_ingestion `
  --currency "USD"
```

```bash
./.venv-local/bin/python -m scripts.local_ingestion --currency "USD"
```

## Automatic categories

Transactions without a category supplied by the source file are categorized from their descriptions. Matching is case-insensitive, and the first matching rule wins. Starter rules cover common groceries, dining, transport, insurance, healthcare, utilities, entertainment, shopping, housing, travel, salary, and fee descriptions. Transfers and unmatched income also receive dedicated fallback categories; unmatched expenses remain `uncategorized`.

The editable rules are stored in `local_data/category_rules.json`. Each rule has a name, a `category_id`, and one or more description keywords. The watcher reloads this file every cycle, so saving a rule change automatically recategorizes existing transactions and refreshes Google Sheets. A category explicitly supplied in a CSV always takes precedence over an inferred category. Statement files are not modified or reparsed when category rules change.

## Backups and privacy

All transaction data and extracted statement content remain on this computer. Back up the entire `local_data` folder periodically. Do not store banking passwords, card CVVs, identity documents, or encryption passwords in the folder.

DuckDB is a dedicated embedded analytical database. If the tracker later outgrows one computer, the canonical schema and deterministic transaction IDs make migration to PostgreSQL or BigQuery straightforward.

## Optional Google Sheets reporting export

The local tracker can publish only its curated reporting tables to a private Google Sheet for use in Looker Studio. Save a Google Desktop OAuth client JSON under `local_data/credentials`, then run:

```powershell
.\.venv-local\Scripts\python.exe -m scripts.sheets_export --setup
```

```bash
./.venv-local/bin/python -m scripts.sheets_export --setup
```

The first run asks for Google authorization, creates `Personal Finance Dashboard Data`, and exports the current DuckDB snapshot. Later additions, changes, and deletions trigger another export automatically while the watcher is running. PDFs and raw parser payloads remain local.
