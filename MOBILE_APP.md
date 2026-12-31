# Android app and desktop sync

The Personal Finance Android app is a self-contained native Kotlin/Jetpack Compose app. It keeps its own local SQLite database (Room) on the phone, works offline, and syncs with this desktop tracker through a small local JSON API. No cloud services, online sign-ups, or paid infrastructure are involved.

- [Desktop API and watcher](#desktop-api-and-watcher)
- [Local account](#local-account)
- [Connect the phone](#connect-the-phone)
- [Build and install the APK](#build-and-install-the-apk)
- [Using the app](#using-the-app)
- [How sync and offline mode work](#how-sync-and-offline-mode-work)
- [API reference](#api-reference)
- [Security and privacy](#security-and-privacy)
- [Testing the desktop side](#testing-the-desktop-side)
- [Troubleshooting](#troubleshooting)

## Desktop API and watcher

`scripts/start_local.py` starts the stack on Windows, Linux, and macOS; `startup/start-local.bat`/`startup/start-local.ps1` (Windows) and `startup/start-local.sh` (Linux/macOS) are thin wrappers around it. The three services run as child processes **in this terminal window**; pressing Ctrl+C or closing the terminal kills all three. Process PIDs are recorded in `local_data/local-processes.json`.

| Process | Command | Purpose |
| --- | --- | --- |
| Watcher | `python -m scripts.local_ingestion --interval 10` | Imports files in `local_data/accounts` and queued phone entries in `local_data/manual_entries` into DuckDB every 10 seconds |
| Dashboard | `streamlit run scripts/local_dashboard.py ...` | The local dashboard at `http://127.0.0.1:8501` |
| Phone API | `python -m scripts.mobile_api ...` | JSON-only API for the Android app on port `8502`, plus a UDP discovery responder on the same port |

The API requires Flask (pinned in `requirements-local.txt`); rerun the setup script or install the requirements into `.venv-local` if you set the environment up before this feature existed.

```bash
# Any OS with Python 3.11+
python scripts/start_local.py            # add --no-browser to skip opening the dashboard
```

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

By default the API listens on `0.0.0.0:8502` so the phone can reach it over home Wi-Fi or Tailscale. Override with `FINANCE_API_HOST` and `FINANCE_API_PORT` if needed (the UDP discovery responder follows the same port). The stop script stops the watcher, dashboard, API, and launcher processes after matching their command lines to the finance modules, so unrelated Python processes are never killed. On all platforms the three services log to `local_data/logs/watcher.log`, `local_data/logs/dashboard.log`, and `local_data/logs/api.log`.

### Manual start (optional)

Windows (PowerShell):

```powershell
$env:FINANCE_DATA_DIR = (Resolve-Path .\local_data).Path
.\.venv-local\Scripts\python.exe -m scripts.mobile_api --data-dir .\local_data --host 0.0.0.0 --port 8502
```

Linux/macOS (bash):

```bash
export FINANCE_DATA_DIR="$PWD/local_data"
./.venv-local/bin/python -m scripts.mobile_api --data-dir ./local_data --host 0.0.0.0 --port 8502
```

Start the watcher separately with `python -m scripts.local_ingestion --interval 10` (from `.venv-local`) if you are not using the start script.

## Local account

There is one account for the shared finance database. It protects the Streamlit dashboard and phone API, and the same username and password work on every computer after that computer syncs with the Stash shared disk. The first user has a stable ID in the database; existing `household_id = "home"` transactions stay associated with that account.

- **Username:** 3 to 32 characters, letters, numbers, dots, dashes, or underscores, starting with a letter or number. Stored lowercase (`Alex.Smith` becomes `alex.smith`).
- **Password:** new accounts require 12 to 128 characters. Older PIN-based account files are imported automatically; log into the dashboard and use **Change password** to upgrade.
- **Storage:** username, stable user ID, salted PBKDF2-HMAC-SHA256 password hash, and hashed phone sessions are stored in `finance.duckdb`, so they move with a successful database sync. The password and raw session token are never stored by the desktop.
- **Create:** either app can create the one account while the shared database has no account. Registration closes after that; use **Log in** on other devices.
- **Sessions:** phone session tokens last 30 days by default and are stored as SHA-256 hashes in the shared database. A session works on another desktop after its database syncs. Changing the password invalidates old sessions; logging out removes the session after database sync.
- **Conflicts:** independent edits to different transaction rows or fields merge automatically. If the same field changed differently on two computers, the app stops and reports the table/key for review while preserving both copies.
- **Rate limiting:** failed logins are rate-limited per client address (8 failures per 5 minutes by default), returning `429 rate_limited` with `Retry-After`.

`local_data/mobile_access.json` and the old `FINANCE_APP_PIN`/`--pin` overrides are no longer used. You can delete any leftover `mobile_access.json`.

## Connect the phone

The phone and laptop must be able to reach each other. On the same home Wi-Fi the app finds the desktop automatically. For Tailscale (or when automatic discovery is blocked), enter the desktop address manually.

### Option A: Home Wi-Fi with automatic discovery (recommended at home)

1. Start the local stack (`startup\start-local.bat` or `startup\start-local.ps1` on Windows, `startup/start-local.sh` on Linux/macOS).
2. Put the phone on the same Wi-Fi network as the laptop. Guest Wi-Fi or networks with client isolation cannot reach the laptop.
3. Open the app. It broadcasts a small UDP probe (`FINANCE_DISCOVER_V1`) to port `8502`; every responding desktop is collected, and the app tries the discovered computers until one accepts your login.
4. Create the shared account once or log in with its username and password. Later sync requests can fail over to another responding desktop using the shared session token.
5. If discovery does not find the laptop, tap the address field in the app and enter the laptop's Wi-Fi address, for example `http://192.168.1.20:8502`. `startup/start-local.ps1` and `startup/start-local.sh` print detected addresses such as `http://192.168.0.8:8502`.

Allow the API through the firewall on private networks:
- **Windows:** allow Python on private networks when prompted. UDP `8502` is needed for automatic discovery and TCP `8502` for sync/upload; if discovery still fails, add an inbound rule for UDP `8502` (or just enter the address manually).
- **Linux:** allow TCP and UDP `8502` if a firewall such as ufw or firewalld is enabled.
- **macOS:** allow incoming connections for Python if the firewall prompts.

Only do this on a network you trust. Check that the API is up from another device with `http://<laptop-ip>:8502/api/ping` (or from the laptop with `http://127.0.0.1:8502/api/ping`).

### Option B: Tailscale (works away from home)

1. Install Tailscale on the laptop and on the Android phone and sign both into the same tailnet.
2. Start the local stack. `tailscale ip -4` shows the laptop's `100.x.y.z` Tailscale address.
3. Allow TCP `8502` through the firewall on the Tailscale interface (UDP discovery usually does not cross Tailscale, so enter the address manually).
4. In the app, open the desktop address field and enter `http://100.x.y.z:8502`, then log in or create your account.

The app allows cleartext HTTP because the Tailscale tunnel already encrypts transport and the API never leaves your devices. Do not port-forward the API to the public internet.

Alternative: keep the API bound to loopback with `$env:FINANCE_API_HOST = '127.0.0.1'` and use Tailscale Serve to terminate HTTPS for port 8502 (`tailscale serve --bg 8502`; see `tailscale serve --help` for your version). Use the resulting `https://<machine>.<tailnet>.ts.net` URL as the desktop address. The app accepts `http://` and `https://` addresses.

## Build and install the APK

The Android project is maintained in the adjacent `personal_finance_tracker_android` repository. It uses Kotlin 2.0.21, Jetpack Compose (Material 3), Room 2.6.1, DataStore, WorkManager, and OkHttp; `minSdk` is 26 (Android 8.0) and `targetSdk` is 35. Run the following commands from the Android repository root.

Prerequisites on the build machine:

- JDK 17 or newer (this machine uses JDK 22 with Java 17 bytecode target).
- Android SDK with platform `android-35` and build-tools `35.0.0`. On this machine the SDK is at `%LOCALAPPDATA%\Android\Sdk`. Create `local.properties` (`sdk.dir=...`) in the Android repository root or set `ANDROID_HOME`.

Build and run unit tests:

```powershell
cd personal_finance_tracker_android
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
.\gradlew.bat testDebugUnitTest assembleDebug
```

The debug APK is written to `app\build\outputs\apk\debug\app-debug.apk`.

### Install on the phone

Easiest over USB with developer options and USB debugging enabled:

```powershell
& "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" install -r .\app\build\outputs\apk\debug\app-debug.apk
```

Or copy `app-debug.apk` to the phone (for example via USB storage or a file transfer) and open it on the phone, allowing "Install unknown apps" for the file manager. This is a debug-signed APK intended for personal sideloading; build a signed release variant if you want to distribute it more widely.

## Using the app

On first launch, the app discovers available desktops and asks for your username and password, with **Log in** and **Create account** buttons. If discovery fails or you are on Tailscale, enter a desktop address (for example `http://192.168.0.8:8502` or `http://100.x.y.z:8502`). The Android app keeps a local copy of transactions, imports, accounts/currencies, pending changes and queued uploads. When the active desktop goes offline, it tries other discovered computers.

| Tab | What it does |
| --- | --- |
| **Dashboard** | Local totals for the chosen currency, account, and date filters: income, expenses, net, transaction count, a 12-month cash-flow bar chart, top spending categories with shares, and the 50 most recent transactions. Date chips offer **All dates**, **Last week**, **Last month**, **Last quarter**, and **Custom range** (Material date-range picker). Pending, sent, and failed phone entries appear here with status pills. A sync card shows the last sync time and sync/sign-in state, with **Sync** or **Sign in**. |
| **Add** | Offline-first expense/income entry with amount, description, account suggestions, date picker, optional category and counterparty. Entries are saved to the phone immediately and queued for the desktop. The queue is listed below the form with cancel/discard actions. |
| **Upload** | Pick a CSV or PDF statement from the phone, choose an account, and save it to the app's private pending uploads. Files are sent to the desktop `accounts\<account>\` folder when reachable. The tab also lists waiting/failed uploads and the 15 most recent desktop imports with status. |
| **Settings** | Shows the signed-in username, desktop address with **Edit** / **Clear**, household, session expiry, last sync, error details, **Sync now**, **Sign in** / **Sign in again** (opens a sign-in dialog over cached data), and **Disconnect & erase local data** (with confirmation). |

Behavior details:

- **Whole ledger on the phone:** every successful sync replaces the on-device Room snapshot with a full copy of transactions, imports, and accounts/currencies. Dashboard, Add, Upload, and Settings all read from the phone, so the full app works with no connection. A failed or skipped sync never clears or replaces the last synced snapshot.
- **Dashboard date filters:** **Last week**, **Last month**, and **Last quarter** are rolling inclusive windows ending today (7, 30, and 90 days), the same ranges as the desktop dashboard's quick buttons. **Custom range** opens a date-range picker and shows the exact dates under the chips. The date filter applies to income, expenses, net, transaction count, the monthly chart, category totals, and recent transactions; the currency and account option lists stay global so you can switch filters even when the current range has no rows. Malformed dates are only hidden while a date filter is active. **All dates** clears the date filter.
- **Offline-first:** adding a transaction or picking a statement works with no connection; changes wait in the phone's queue.
- **Watcher latency:** after a transaction or upload is accepted by the desktop API, the watcher imports it within about 10 seconds. The app automatically runs follow-up syncs (at roughly 11, 22, and 33 seconds) so the confirmed rows replace the pending ones without manual refreshing.
- **When the app syncs:** every time the app opens or is brought back from the background to the foreground, right after you sign in, and whenever you tap **Sync** (on the Dashboard sync card or in Settings). Adding a transaction or uploading a statement also syncs immediately, and while the app stays open it runs brief follow-up syncs (at roughly 11, 22, and 33 seconds) so confirmed rows replace the pending ones. There is no periodic or background polling: once open, the app syncs only on demand or after you queue something. Any periodic work left over from older builds is cancelled on launch.
- **Failed items:** if the desktop rejects an entry or statement (validation error, unsupported file, too large), the item is marked failed with the reason and is not retried automatically. Discard it or fix the issue and add it again. Network outages leave items queued for the next sync.
- **Session expiry / no sync:** if the token expires or no discovered desktop is reachable, the app keeps showing the last synced copy and queued changes. It shows a **Sign in** prompt over cached data when credentials are needed. Onboarding only appears on a fresh install or after **Disconnect & erase local data**.
- **Desktop address changes:** if the laptop's IP address changes (new Wi-Fi/DHCP lease), use **Sign in** or **Settings → Desktop address** to edit the address. Clearing the address keeps your cached data; the app can discover the desktop again on the local network or you can enter a new address.
- **Erase local data:** removes the phone's Room database, pending changes, and copied statement files. The desktop tracker and its `local_data` are never modified by this action.

## How sync and offline mode work

```text
Phone (Room DB)                         Laptop (local_data)
  pending_transactions  --POST /api/transactions-->  manual_entries/<uuid>.json
  pending_uploads       --POST /api/upload-------->  accounts/<account>/<file>
                                                          |
                                                          v  watcher (every 10s)
                                                       DuckDB (finance.duckdb)
                                                          |
  transactions/imports  <--GET /api/sync-------------  snapshot from DuckDB
```

1. Each sync first pushes queued transactions (`POST /api/transactions`, JSON). The app sends the pending row's UUID as `transaction_id`; the API validates it (or generates one when omitted), writes an atomic JSON entry to `local_data/manual_entries/<uuid>.json`, and returns `202`. Re-sending the same ID replaces that entry, and the watcher upserts the row idempotently.
2. It then pushes queued uploads (`POST /api/upload`, multipart) to a temporary folder outside `accounts`, validates extension/account/size, and atomically moves the file into `accounts\<account>\` with collision-safe naming (`statement_1.csv`). The watcher's existing SHA-256 dedupe handles identical contents.
3. The watcher drains `manual_entries`: valid entries are upserted into DuckDB as `source_system = 'mobile_manual'` with idempotent `transaction_id` replacement (delete + insert), then the file is removed. Invalid entries are quarantined as `*.json.invalid` (or `*.json.<n>.invalid`) and counted in the run summary. Category rules run after the drain, so blank categories are filled by the desktop rules and recategorized if rules change later.
4. Finally the app calls `GET /api/sync`, which builds a full snapshot from `v_transactions` and `inbox_files` (scoped to the household), replaces its local snapshot tables in one Room transaction, deletes pending items whose IDs are now in the snapshot (the phone-sent UUID and the snapshot transaction match), and updates the last-sync time. If any earlier step fails, the existing on-device snapshot is left untouched so the latest synced version stays available.

DuckDB still has a single writer: the watcher. The API only reads DuckDB for `/api/sync` and never writes to it; phone writes go through the same file-queue mechanism as drag-and-drop statements.

## API reference

All responses are JSON. Protected endpoints require `Authorization: Bearer <token>`.

| Method and path | Auth | Request | Response |
| --- | --- | --- | --- |
| `GET /api/ping` | no | - | `200 {"service":"personal-finance-tracker","api_version":1,"server_time":"...","account_configured":true,"hostname":"..."}` |
| `POST /api/register` | no | `{"username":"alex","password":"a long password"}` | `201 {"token","expires_at","server_time","household_id","default_currency","api_version","username","user_id"}`; `409 account_exists` if an account already exists; `400 invalid_username` / `invalid_password` / `invalid_request` |
| `POST /api/login` | no | `{"username":"alex","password":"a long password"}` | `200 {"token","expires_at","server_time","household_id","default_currency","api_version","username","user_id"}`; `409 account_not_setup` before an account exists; `400 username_required` / `password_required` / `invalid_request`; `401 invalid_credentials`; `429 rate_limited` with `Retry-After` |
| `POST /api/logout` | yes | - | `200 {"status":"ok"}` (revokes the token) |
| `GET /api/sync` | yes | - | `200` full snapshot: `household_id`, `default_currency`, `initialized`, `accounts`, `currencies`, `transactions[]`, `imports[]`; waits briefly for watcher writes, then `503 database_busy` if DuckDB stays locked |
| `POST /api/transactions` | yes | `{"transaction_id":"<uuid>"?,"date":"YYYY-MM-DD","description","amount","type":"expense"\|"income","account","currency","category"?, "counterparty"?}` | `202 {"status":"queued","transaction_id","account_id","amount","currency","message"}` (`invalid_transaction_id` for a malformed ID) |
| `POST /api/upload` | yes | multipart form fields `account`, `file` (`.csv` or `.pdf`) | `201 {"status":"queued","account_id","file_name","size_bytes","message"}`; `413 file_too_large` above 25 MB by default |

Validation errors return `400` with `{"error":"code","message":"..."}`. Session tokens last 30 days by default and are saved as SHA-256 hashes in the shared database. Database sync errors return `409 database_sync_conflict` with a review message and preserve both copies. Failed logins are rate-limited per client address (8 failures per 5 minutes by default). API responses send `Cache-Control: no-store` and basic security headers.

### LAN discovery

The API process also listens on UDP port `8502` (same as the API port). The Android app broadcasts the ASCII datagram `FINANCE_DISCOVER_V1` to `255.255.255.255:8502` and to each network interface's broadcast address. A matching responder replies to the sender with JSON:

```json
{
  "service": "personal-finance-tracker",
  "api_version": 1,
  "api_port": 8502,
  "account_configured": true,
  "name": "DESKTOP-HOSTNAME"
}
```

Other datagrams are ignored. The app builds `http://<responder-ip>:<api_port>` for every reply, authenticates against those candidates, and keeps the saved or manually entered address as its preferred endpoint.

Example from PowerShell:

```powershell
$login = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8502/api/login `
  -ContentType 'application/json' -Body '{"username":"alex","password":"a long password"}'
$headers = @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Uri http://127.0.0.1:8502/api/sync -Headers $headers
```

## Security and privacy

- Finance data stays on the phone, each computer's local database, and the Stash shared database. This app sends Android sync requests directly to a running desktop; it does not use a hosted finance sync service.
- The app's manifest sets `allowBackup="false"` and allows cleartext traffic so it can talk to the local/Tailscale API. Use Tailscale or a trusted home network; never expose port `8502` to the internet.
- The password is never stored on the phone or in plain text on the laptop. `finance.duckdb` stores a salted PBKDF2-HMAC-SHA256 hash, stable user ID, and SHA-256 hashes of active session tokens. The Android session token is in app-private DataStore. Protect both the laptop and the Stash disk, since they hold the finance data and account records.
- Statement files picked on the phone are copied into app-private storage (`filesDir/pending_uploads`) and deleted after the desktop accepts them (or when you discard/erase). The desktop copy lives in `local_data/accounts` and is covered by your normal `local_data` backups.
- Anyone with access to a computer's local database or the Stash database can read transaction data; protect those files and back up the Stash database appropriately.

## Testing the desktop side

```powershell
.\.venv-local\Scripts\python.exe -m unittest scripts.test_local_accounts scripts.test_local_dashboard scripts.test_mobile_api scripts.test_local_ingestion scripts.test_start_local scripts.test_up_bank scripts.test_database_lock -v
```

```bash
./.venv-local/bin/python -m unittest scripts.test_local_accounts scripts.test_local_dashboard scripts.test_mobile_api scripts.test_local_ingestion scripts.test_start_local scripts.test_up_bank scripts.test_database_lock -v
```

`scripts/test_local_accounts.py` covers shared user records, password validation/hashing, legacy account migration, and session invalidation. `scripts/test_database_sync.py` covers fast-forward sync, automatic row/field merges, and preserved conflicts. `scripts/test_mobile_api.py` covers registration, login/rate limiting, shared session persistence, UDP discovery, auth enforcement, snapshot construction, transaction validation and watcher import, upload safety, and error responses. `scripts/test_local_ingestion.py` covers statement ownership across devices as well as manual-entry drain, upsert, quarantine, and rule recategorization. Android unit tests (`.\gradlew.bat testDebugUnitTest`) cover dashboard calculations, formatting/validation, session policy, discovery parsing, and snapshot parsing.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| App can't find the desktop automatically | Laptop is awake and the start script (`startup/start-local.ps1` / `startup/start-local.sh`) is running, both devices are on the same non-guest Wi-Fi, and the firewall allows UDP `8502` and TCP `8502` (or Python) on private networks. Open the desktop address field in the app and enter `http://<laptop-ip>:8502`. Test `/api/ping` from the phone browser. |
| App says it can't reach the desktop app | Laptop is awake, the start script is running, both devices are on the same Wi-Fi or Tailscale, the firewall allows TCP `8502`, and the address is right (including `http://` and `:8502`). On Tailscale, enter `http://100.x.y.z:8502` manually. |
| "Incorrect username or password" | Usernames are not case-sensitive. Use the shared database account. Wait 5 minutes if you hit the rate limit. |
| "The shared database already has an account" | Use **Log in** instead of **Create account**. |
| "No account exists in the shared database yet" | Open the dashboard (`http://127.0.0.1:8501`) or Android app and create the account with **Create account** first. |
| Forgot username or password | Current account recovery is manual. Legacy PIN accounts can be upgraded through **Change password** in the desktop dashboard. |
| Sign-in keeps asking for credentials after API restart | Sessions are saved in DuckDB and survive restarts. If the password changed or 30 days passed, sign in again. |
| Database sync needs review | The same field changed differently on two computers. Keep both files intact and review the table/key in the sync error before resolving it. |
| Entry stays "Waiting to sync" | Desktop unreachable or watcher not running: check the Dashboard sync card error and ensure the watcher process is alive. Queued items are retried on the next sync. |
| Entry shows "Failed" | The desktop API rejected it (for example an invalid amount or unsupported file). Read the reason shown under the item, discard it, and re-add with corrected details. |
| Upload shows "Waiting to upload" after being accepted | The API accepted the file and it is waiting in the desktop `accounts` folder for the watcher; follow-up syncs will show the import in "Recent desktop imports". |
| Upload failed with "Only CSV and PDF statements are supported" | The file name must end in `.csv` or `.pdf`; re-pick the correct file. Files over 25 MB are rejected. |
| Session expired banner | The token lifetime elapsed (30 days), the password changed, or the token was revoked. The app stays on cached data; tap **Sign in** and enter your username and password. |
| App shows cached data without syncing | The desktop is off/unreachable, the session expired, the desktop address was cleared or changed, or the phone is offline. Check the Dashboard sync card for the reason; set the desktop address in **Sign in** or **Settings → Desktop address**. The latest synced copy stays usable; sync runs the next time you open or resume the app, tap **Sync**, or sign in. |
| Watcher stopped importing | Run the stop script (`startup/stop-local.ps1` / `startup/stop-local.sh`) then the start script, and check the API log (`local_data/logs/api.log`). Invalid manual entries are quarantined next to the queue as `*.json.invalid`. |
