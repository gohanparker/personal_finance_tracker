# Free local setup

This version needs no paid services, billing account, database server, or paid dashboard. Google Drive sync for Up Bank transactions is optional and uses a free Google account. For the shortest path from install to running, see [QUICKSTART.md](QUICKSTART.md).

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
  finance.duckdb  Local working database
  database-sync.json  Optional shared-disk sync target
  device-id.json             This computer's statement-ingestion identity
  database-sync-state.json   This computer's last shared-database sync
  database-sync-base.duckdb  Last common copy used for safe three-way merges
  up_api_token              Optional Up Bank Personal Access Token (keep private)
  up_sync_state.json        Up Bank/Drive sync status shown in the dashboard
  google-drive.json         Optional Google Drive folder configuration for Up sync
  credentials/              Private Google OAuth client JSON and tokens (never share)
```

Only the folder-name skeleton `account_folders.json` is tracked in Git. Adding an account in the dashboard's **Accounts** tab creates its folder under `local_data/accounts/` and records it in `account_folders.json`. Setup, the watcher, and the phone API also create any missing folders listed there and never delete or overwrite existing folders or files. The folders and statements themselves stay inside the gitignored `local_data/` folder.

A lightweight Python process recursively reconciles `accounts` with DuckDB every 10 seconds. The first folder below `accounts` becomes the stable account ID: for example, `accounts/Amex Platinum/statement.pdf` produces `account_id = amex_platinum`. Imported files stay in their account folder. Adding or changing a file updates its transactions, and deleting it removes its transactions. Unsupported or ambiguous files also remain in `accounts` and appear as `Needs Review` on the dashboard. A Streamlit dashboard is available only on your computer at `http://127.0.0.1:8501`. Its sidebar filters by account, currency, and transaction dates, with quick rolling ranges **Last week** (7 days), **Last month** (30 days), **Last quarter** (90 days), and **Last year** (365 days) ending today, plus **Last cal month** (the previous full calendar month), **Last cal year** (the previous full calendar year), **All dates**, and a custom date picker. Each sign-in opens the Overview on **Last week** by default, and its metrics, charts, and category drilldown update to match the selected date range. The same quick ranges are available on the Android dashboard.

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

On first start, open the dashboard (`http://127.0.0.1:8501`) or Android app and create one username and password. New passwords need at least 12 characters. The salted PBKDF2 password hash and stable user ID are stored in `finance.duckdb`; the same login works on each computer after its local database syncs with the Stash shared disk. Older `account.json` accounts are imported automatically and can be upgraded from the dashboard's **Change password** section.

Each computer keeps its own local DuckDB copy and syncs it with the Stash copy configured in `database-sync.json`. Independent changes to different transactions or fields are merged automatically. If both copies changed the same field differently, syncing stops and reports the affected table/key while preserving both database files for review. Statement-file tracking is scoped by a per-computer device ID, so a machine only removes transactions from its own missing statement files.

On home Wi-Fi the Android app discovers all available desktops over UDP port `8502` and connects to a responding computer. Sync requests can switch to another discovered desktop if the active one is unavailable. For Tailscale or blocked networks, enter a desktop address (`http://<laptop-ip>:8502`) in the app. See [MOBILE_APP.md](MOBILE_APP.md) for connection details and APK build instructions.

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

## Up Bank API sync

Up Bank has a free personal API. Create a Personal Access Token in the Up app under **Data sharing → Personal Access Token**, then save it to `local_data/up_api_token` with no extra text:

```bash
install -m 600 /dev/null local_data/up_api_token
# paste the token into the file and save
```

On Windows, create `local_data\up_api_token` in a text editor and keep it private. Alternatively, set the `UP_API_TOKEN` environment variable, point `UP_API_TOKEN_FILE` at a token file, or pass `--token-file PATH` to `ping`/`sync`.

Test the token and run a manual sync from the repository root:

```bash
./.venv-local/bin/python -m scripts.up_bank ping
./.venv-local/bin/python -m scripts.up_bank sync
```

```powershell
.\.venv-local\Scripts\python.exe -m scripts.up_bank ping
.\.venv-local\Scripts\python.exe -m scripts.up_bank sync
```

When a token is configured, the normal local stack's watcher syncs automatically at startup and every 5 minutes (change with `python -m scripts.local_ingestion --up-sync-interval N`, or set `0` to disable). All Up accounts (Spending and Savers) import into the `up` account ID; use `--account-id` with `scripts.up_bank sync` or `--up-account-id` with `scripts.local_ingestion` to file them elsewhere. Only settled transactions are imported, so pending card holds appear after they settle. Internal transfers between Up accounts are stored as `transfer` rows so they do not inflate income or expense totals. Up transactions use the same local keyword rules in `local_data/category_rules.json`; Up's own categories remain in the stored raw payload.

The first sync fetches your full settled history. Later syncs re-check the last 30 days for late settlements, and a full reconciliation runs weekly (or when you pass `--full`) to pick up older changes and remove transactions Up no longer returns. The dashboard sidebar shows the last sync time and any sync error. Because API-synced transactions come straight from Up, do not also drop an Up CSV export into `local_data/accounts/up` or the transactions will be imported twice. If the local stack is already running, let the watcher handle syncing before running a manual `sync` command; only one process can write to the DuckDB file at a time (`ping` is always safe).

The token stays in the gitignored `local_data` folder. Revoke or replace it from the Up app's Data sharing screen if it leaks or expires. If you back up `local_data`, keep `up_api_token` out of shared copies. Sync status is stored in `local_data/up_sync_state.json`.

## Google Drive sync for Up data

Google Drive sync is optional and only covers Up Bank rows. It stores a versioned JSON snapshot named `up_transactions.json` in a private Drive folder (default `Personal Finance Tracker`) so a second computer can load the same Up data without moving statements, manual entries, or the DuckDB file. The local DuckDB still keeps its own Up mirror for the dashboard fallback, phone API, and offline use.

### One-time Google setup

1. In the Google Cloud Console (<https://console.cloud.google.com/>), create or select a project and enable **Google Drive API** under **APIs & Services → Library**. A billing account is not required.
2. On **APIs & Services → OAuth consent screen**, configure the app for personal use. For a personal Gmail account, choose External and add your own Google account as a test user. If your app stays in testing mode, Google may expire the saved authorization after 7 days; rerun setup if that happens.
3. On **APIs & Services → Credentials**, create an **OAuth client ID** of type **Desktop app** and download the JSON. Save it as `local_data/credentials/google-oauth-client.json`.
4. Run the setup command from the repository root and approve access in the browser:

   ```bash
   ./.venv-local/bin/python -m scripts.google_drive setup
   ```

   ```powershell
   .\.venv-local\Scripts\python.exe -m scripts.google_drive setup
   ```

The command creates or reuses the Drive folder and saves `local_data/google-drive.json` (folder and snapshot IDs) plus `local_data/credentials/google-drive-token.json`. It requests only the `drive.file` scope, which lets the tracker manage files it creates or opens. Use `--folder-name "My Finance"` for a different folder name. On a computer without a browser session, `--no-browser` writes the consent URL to `local_data/credentials/google-drive-authorization-url.txt` and waits for the redirect on the local machine.

Verify and manage the connection:

```bash
./.venv-local/bin/python -m scripts.google_drive status
./.venv-local/bin/python -m scripts.google_drive push-up   # upload current local Up mirror now
./.venv-local/bin/python -m scripts.google_drive pull-up   # validate the Drive snapshot and print its first row
```

### How sync works

- When the desktop app opens, it first pulls the Drive Up snapshot into the local DuckDB mirror, then, if `up_api_token` is configured, fetches the latest Up transactions and pushes a fresh snapshot back to Drive. Opening the browser dashboard, starting the watcher, and each periodic watcher sync use this same path.
- On a computer with Drive configured but no Up token, the desktop still pulls the Drive snapshot and the dashboard shows Up rows directly from Drive. Bank statements and manual entries remain local to that computer.
- The dashboard merges Up rows from `up_transactions.json` with local non-Up transactions, and shows `Up data source: Google Drive` in the sidebar. If Drive is unreachable or the snapshot is missing, it shows a warning and uses the local Up mirror instead.
- A second computer should use the same Desktop OAuth client JSON from the same Google Cloud project and sign in with the same Google account, then run `scripts.google_drive setup`. It finds and reuses the existing `Personal Finance Tracker` folder. Do not copy tokens or share `local_data/credentials/`; each computer authorizes itself.
- `push-up` reads the current DuckDB mirror, so stop the local stack or let the watcher handle syncing if you are not sure whether a sync is running.

## Automatic categories

Transactions without a category supplied by the source file are categorized from their descriptions. Matching is case-insensitive, and the first matching rule wins. Starter rules cover common groceries, dining, transport, insurance, healthcare, utilities, entertainment, shopping, housing, travel, salary, and fee descriptions. Transfers and unmatched income also receive dedicated fallback categories; unmatched expenses remain `uncategorized`.

The editable rules are stored in `local_data/category_rules.json`. Each rule has a name, a `category_id`, and one or more description keywords. The watcher reloads this file every cycle, so saving a rule change automatically recategorizes existing transactions and refreshes Google Sheets. A category explicitly supplied in a CSV always takes precedence over an inferred category. Statement files are not modified or reparsed when category rules change.

You can also override a category manually. In the dashboard, click a spending category bar to open its transaction drilldown, then change the **Category** cell for a transaction. Drag across cells in the drilldown table to see a running sum of the selected **amount** cells below the table. You can choose an existing category or choose **New category…** to create one (for example `Pet Care` is saved as `pet_care`). The change applies to every current and future transaction for that vendor across the household, matching the counterparty or, when that is missing, the exact description. The vendor rule is saved in the synchronized database, so later statement imports, manual entries, Up syncs, and other computers using the same database receive the same category. Manual overrides take precedence over CSV categories and keyword rules, survive watcher recategorization and Up sync, and update the charts immediately. For Up transactions, vendor rules and overrides are stored in the Google Drive snapshot as well, so other computers using the same Drive folder receive them.

## Database sync, backups, and privacy

The working database lives on the computer at `local_data/finance.duckdb` by default. To keep a synchronized copy on another disk, create `local_data/database-sync.json` with an absolute remote path:

```json
{"remote_path": "/path/to/shared-disk/finance.duckdb"}
```

The dashboard, watcher, and phone API compare the local and remote database copies at startup and during ingestion. Sync compares file hashes with a saved common version instead of relying on modification times. If one copy changed since the last sync, it safely replaces the unchanged copy. If the stash disk is unavailable, the app keeps using the local database and syncs when the disk is available again. If both copies changed independently, sync stops and reports a conflict while preserving both files. `database-sync-state.json` is created locally to record this computer's last common version. Each computer using the shared database needs its own local data folder and sync configuration. On a new computer, configure the remote path before the first database bootstrap so the existing remote copy is downloaded. You can override the local working path with `FINANCE_DATABASE_PATH` or the remote path with `FINANCE_REMOTE_DATABASE_PATH`.

DuckDB coordinates concurrent writers with file locks. Do not open the shared copy directly from multiple computers or operating systems; each computer should use its local working copy and let the tracker sync the shared copy. Back up both `local_data` and the external database periodically. Do not store banking passwords, card CVVs, identity documents, or encryption passwords in either location.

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
