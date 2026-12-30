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

There is one local account per desktop, made of a username and a PIN. It protects the Streamlit dashboard and the phone API, and it is the same account for both: create it in whichever app you open first, then log in with the same username and PIN in the other app. Existing transactions and `household_id = "home"` data are untouched.

- **Username:** 3 to 32 characters, letters, numbers, dots, dashes, or underscores, starting with a letter or number. Stored lowercase (`Alex.Smith` becomes `alex.smith`).
- **PIN:** 4 to 12 digits.
- **Storage:** `local_data/account.json` (mode `0600`), containing the username, a random salt, and a PBKDF2-HMAC-SHA256 hash of the PIN (200,000 iterations). The PIN itself is never stored.
- **Create:** the dashboard shows **Create your account** until an account exists, and the Android app offers **Create account**. The API's `POST /api/register` only works while no account exists; once one does it returns `409 account_exists` and you log in instead. The dashboard can still create a new account only when `account.json` is absent.
- **Log in / log out:** the dashboard asks for username and PIN on each new browser session and has a **Log out** button in the sidebar. The Android app keeps its session token until it expires (30 days), you sign in again, or you disconnect.
- **Forgot the PIN?** Delete `local_data/account.json` (and optionally `local_data/mobile_sessions.json`), then create a new account in the dashboard or Android app. Recreating the account invalidates all existing app sessions, so Android must sign in with the new username and PIN. Data is not affected.
- **Sessions:** app session tokens are stored hashed in `local_data/mobile_sessions.json` (version 2) bound to the account fingerprint, so they survive API/desktop restarts. Recreating the account, changing the PIN, logging out, or deleting that file invalidates saved sessions. Old version 1 session files are ignored.
- **Rate limiting:** failed logins are rate-limited per client address (8 failures per 5 minutes by default), returning `429 rate_limited` with `Retry-After`.

`local_data/mobile_access.json` and the old `FINANCE_APP_PIN`/`--pin` overrides are no longer used. You can delete any leftover `mobile_access.json`.

## Connect the phone

The phone and laptop must be able to reach each other. On the same home Wi-Fi the app finds the desktop automatically. For Tailscale (or when automatic discovery is blocked), enter the desktop address manually.

### Option A: Home Wi-Fi with automatic discovery (recommended at home)

1. Start the local stack (`startup\start-local.bat` or `startup\start-local.ps1` on Windows, `startup/start-local.sh` on Linux/macOS).
2. Put the phone on the same Wi-Fi network as the laptop. Guest Wi-Fi or networks with client isolation cannot reach the laptop.
3. Open the app. It broadcasts a small UDP probe (`FINANCE_DISCOVER_V1`) to port `8502`; the desktop API answers with its name, API port, and whether an account exists, and the app fills in the desktop address.
4. Create an account or log in with the same username and PIN as the dashboard. If no account exists yet, either app can create it.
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

The Android project lives in `android/`. It uses Kotlin 2.0.21, Jetpack Compose (Material 3), Room 2.6.1, DataStore, WorkManager, and OkHttp; `minSdk` is 26 (Android 8.0) and `targetSdk` is 35.

Prerequisites on the build machine:

- JDK 17 or newer (this machine uses JDK 22 with Java 17 bytecode target).
- Android SDK with platform `android-35` and build-tools `35.0.0`. On this machine the SDK is at `%LOCALAPPDATA%\Android\Sdk` and `android\local.properties` points at it. On another machine, edit `android\local.properties` (`sdk.dir=...`) or set `ANDROID_HOME`.

Build and run unit tests:

```powershell
cd android
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
.\gradlew.bat testDebugUnitTest assembleDebug
```

The debug APK is written to `android\app\build\outputs\apk\debug\app-debug.apk`.

### Install on the phone

Easiest over USB with developer options and USB debugging enabled:

```powershell
& "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" install -r .\android\app\build\outputs\apk\debug\app-debug.apk
```

Or copy `app-debug.apk` to the phone (for example via USB storage or a file transfer) and open it on the phone, allowing "Install unknown apps" for the file manager. This is a debug-signed APK intended for personal sideloading; build a signed release variant if you want to distribute it more widely.

## Using the app

On first launch, the app looks for your desktop on the local network and asks for your username and PIN, with **Log in** and **Create account** buttons. If discovery fails or you are on Tailscale, open the desktop address field and enter the address (for example `http://192.168.0.8:8502` or `http://100.x.y.z:8502`). Once signed in, the app opens straight into its full local copy — transactions, imports, accounts/currencies, pending changes and queued uploads — even when the laptop is off or the session needs renewing.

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
- **Session expiry / no sync:** if the token expires, the desktop returns 401, or the desktop is unreachable, the app keeps showing the last synced copy and your queued changes. It clears an expired token and shows a **Sign in** prompt on the Dashboard and Settings. Signing in opens a dialog over the cached data (username, PIN, and the desktop address if needed) without erasing anything; queued entries sync after sign-in. Onboarding only appears on a fresh install or after **Disconnect & erase local data**.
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
| `POST /api/register` | no | `{"username":"alex","pin":"2468"}` | `201 {"token","expires_at","server_time","household_id","default_currency","api_version","username"}`; `409 account_exists` if an account already exists; `400 invalid_username` / `invalid_pin` / `invalid_request` |
| `POST /api/login` | no | `{"username":"alex","pin":"2468"}` | `200 {"token","expires_at","server_time","household_id","default_currency","api_version","username"}`; `409 account_not_setup` before an account exists; `400 username_required` / `pin_required` / `invalid_request`; `401 invalid_credentials`; `429 rate_limited` with `Retry-After` |
| `POST /api/logout` | yes | - | `200 {"status":"ok"}` (revokes the token) |
| `GET /api/sync` | yes | - | `200` full snapshot: `household_id`, `default_currency`, `initialized`, `accounts`, `currencies`, `transactions[]`, `imports[]`; waits briefly for watcher writes, then `503 database_busy` if DuckDB stays locked |
| `POST /api/transactions` | yes | `{"transaction_id":"<uuid>"?,"date":"YYYY-MM-DD","description","amount","type":"expense"\|"income","account","currency","category"?, "counterparty"?}` | `202 {"status":"queued","transaction_id","account_id","amount","currency","message"}` (`invalid_transaction_id` for a malformed ID) |
| `POST /api/upload` | yes | multipart form fields `account`, `file` (`.csv` or `.pdf`) | `201 {"status":"queued","account_id","file_name","size_bytes","message"}`; `413 file_too_large` above 25 MB by default |

Validation errors return `400` with `{"error":"code","message":"..."}`. Session tokens last 30 days by default and are saved as SHA-256 hashes in `local_data/mobile_sessions.json` (version 2), bound to the account fingerprint, so restarting the API keeps the tablet signed in. Logging out, recreating the account, or deleting that file invalidates saved sessions. Failed logins are rate-limited per client address (8 failures per 5 minutes by default). API responses send `Cache-Control: no-store` and basic security headers.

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

Other datagrams are ignored. The app builds `http://<responder-ip>:<api_port>` and falls back to the saved or manually entered address when no reply arrives.

Example from PowerShell:

```powershell
$login = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8502/api/login `
  -ContentType 'application/json' -Body '{"username":"alex","pin":"2468"}'
$headers = @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Uri http://127.0.0.1:8502/api/sync -Headers $headers
```

## Security and privacy

- Data stays on the phone and the laptop. There is no cloud dependency, analytics, or third-party service.
- The app's manifest sets `allowBackup="false"` and allows cleartext traffic so it can talk to the local/Tailscale API. Use Tailscale or a trusted home network; never expose port `8502` to the internet.
- The PIN is never stored on the phone or in plain text on the laptop. `local_data/account.json` stores only a salted PBKDF2-HMAC-SHA256 hash of the PIN plus the username. The session token is stored in app-private DataStore and replaced on each sign-in. The API stores only SHA-256 hashes of active tokens with their expiry and account binding in `local_data/mobile_sessions.json` (mode `0600`); logging out, recreating the account, or disconnecting clears sessions.
- Statement files picked on the phone are copied into app-private storage (`filesDir/pending_uploads`) and deleted after the desktop accepts them (or when you discard/erase). The desktop copy lives in `local_data/accounts` and is covered by your normal `local_data` backups.
- Anyone with access to the laptop's `local_data` folder can read your transaction data and replace `account.json`; protect the laptop account and back up `local_data` appropriately.

## Testing the desktop side

```powershell
.\.venv-local\Scripts\python.exe -m unittest scripts.test_local_accounts scripts.test_local_dashboard scripts.test_mobile_api scripts.test_local_ingestion scripts.test_start_local scripts.test_up_bank scripts.test_database_lock -v
```

```bash
./.venv-local/bin/python -m unittest scripts.test_local_accounts scripts.test_local_dashboard scripts.test_mobile_api scripts.test_local_ingestion scripts.test_start_local scripts.test_up_bank scripts.test_database_lock -v
```

`scripts/test_local_accounts.py` covers account creation, username/PIN validation, PIN hashing, fingerprint changes, and corrupt files. `scripts/test_local_dashboard.py` covers the dashboard create-account/login/logout gate, the rolling quick date presets, custom/All-dates filtering, clickable category-chart drill-down, lock-waiting reads, and the Up Bank sync status caption. `scripts/test_database_lock.py` covers cross-process read/write lock coordination and DuckDB lock retries. `scripts/test_google_drive.py` covers Google Drive Up snapshot setup, upload/download, validation, and error handling. `scripts/test_mobile_api.py` covers registration, login/rate limiting, session v2 persistence across restarts, account fingerprint invalidation, UDP discovery, auth enforcement, snapshot construction (including household filtering), transaction validation and watcher import, upload safety (path traversal names, collision-safe naming, size limits, cleanup), and error responses. `scripts/test_local_ingestion.py` includes manual-entry drain, upsert, quarantine, and rule recategorization tests. `scripts/test_start_local.py` covers launcher port probing, process-file liveness/staleness, and phone address filtering. `scripts/test_up_bank.py` covers Up Bank token lookup, API pagination/retries, transaction conversion, idempotent sync and reconciliation, Google Drive snapshot push/pull, and startup/watcher auto-sync error handling. Android unit tests (`.\gradlew.bat testDebugUnitTest`) cover dashboard calculations with date ranges, date preset/custom range resolution, formatting/validation, session policy, discovery protocol, and snapshot parsing.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| App can't find the desktop automatically | Laptop is awake and the start script (`startup/start-local.ps1` / `startup/start-local.sh`) is running, both devices are on the same non-guest Wi-Fi, and the firewall allows UDP `8502` and TCP `8502` (or Python) on private networks. Open the desktop address field in the app and enter `http://<laptop-ip>:8502`. Test `/api/ping` from the phone browser. |
| App says it can't reach the desktop app | Laptop is awake, the start script is running, both devices are on the same Wi-Fi or Tailscale, the firewall allows TCP `8502`, and the address is right (including `http://` and `:8502`). On Tailscale, enter `http://100.x.y.z:8502` manually. |
| "Incorrect username or PIN" | Usernames are not case-sensitive and the PIN is the 4–12 digit PIN set in either app. Wait 5 minutes if you hit the rate limit. |
| "This desktop already has an account" | One account exists per desktop: use **Log in** instead of **Create account**, or create the account in the dashboard first. |
| "No account exists on this desktop yet" | Open the dashboard (`http://127.0.0.1:8501`) or the Android app and create the account with **Create account** first. |
| Forgot username or PIN | Delete `local_data/account.json` and `local_data/mobile_sessions.json` on the laptop, then create a new account in the dashboard or app. Data is unchanged; the tablet must sign in again. |
| Sign-in keeps asking for credentials after API restart | Sessions are saved in `local_data/mobile_sessions.json` and survive restarts. If that file was deleted, the account was recreated, or 30 days passed, sign in again with your username and PIN. |
| Entry stays "Waiting to sync" | Desktop unreachable or watcher not running: check the Dashboard sync card error and ensure the watcher process is alive. Queued items are retried on the next sync. |
| Entry shows "Failed" | The desktop API rejected it (for example an invalid amount or unsupported file). Read the reason shown under the item, discard it, and re-add with corrected details. |
| Upload shows "Waiting to upload" after being accepted | The API accepted the file and it is waiting in the desktop `accounts` folder for the watcher; follow-up syncs will show the import in "Recent desktop imports". |
| Upload failed with "Only CSV and PDF statements are supported" | The file name must end in `.csv` or `.pdf`; re-pick the correct file. Files over 25 MB are rejected. |
| Session expired banner | The token lifetime elapsed (30 days), the account was recreated or the PIN changed, or the token was revoked. The app stays on your cached data; tap **Sign in**, enter your username and PIN, and syncing resumes without erasing anything. |
| App shows cached data without syncing | The desktop is off/unreachable, the session expired, the desktop address was cleared or changed, or the phone is offline. Check the Dashboard sync card for the reason; set the desktop address in **Sign in** or **Settings → Desktop address**. The latest synced copy stays usable; sync runs the next time you open or resume the app, tap **Sync**, or sign in. |
| Watcher stopped importing | Run the stop script (`startup/stop-local.ps1` / `startup/stop-local.sh`) then the start script, and check the API log (`local_data/logs/api.log`). Invalid manual entries are quarantined next to the queue as `*.json.invalid`. |
