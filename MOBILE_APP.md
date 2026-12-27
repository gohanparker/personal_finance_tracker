# Android app and desktop sync

The Personal Finance Android app is a self-contained native Kotlin/Jetpack Compose app. It keeps its own local SQLite database (Room) on the phone, works offline, and syncs with this desktop tracker through a small local JSON API. No cloud services, accounts, or paid infrastructure are involved.

- [Desktop API and watcher](#desktop-api-and-watcher)
- [Connect the phone](#connect-the-phone)
- [Build and install the APK](#build-and-install-the-apk)
- [Using the app](#using-the-app)
- [How sync and offline mode work](#how-sync-and-offline-mode-work)
- [API reference](#api-reference)
- [Security and privacy](#security-and-privacy)
- [Troubleshooting](#troubleshooting)

## Desktop API and watcher

`scripts/start-local.ps1` (Windows) and `scripts/start-local.sh` (Linux/macOS) start three background processes and record their PIDs in `local_data/local-processes.json`:

| Process | Command | Purpose |
| --- | --- | --- |
| Watcher | `python -m scripts.local_ingestion --interval 10` | Imports files in `local_data/accounts` and queued phone entries in `local_data/manual_entries` into DuckDB every 10 seconds |
| Dashboard | `streamlit run scripts/local_dashboard.py ...` | The local dashboard at `http://127.0.0.1:8501` |
| Phone API | `python -m scripts.mobile_api ...` | JSON-only API for the Android app on port `8502` |

The API requires Flask (pinned in `requirements-local.txt`); rerun the setup script or install the requirements into `.venv-local` if you set the environment up before this feature existed.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-local.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\stop-local.ps1
```

```bash
./scripts/start-local.sh            # add --no-browser to skip opening the dashboard
./scripts/stop-local.sh
```

By default the API listens on `0.0.0.0:8502` so the phone can reach it over Tailscale or home Wi-Fi. Override with `FINANCE_API_HOST` and `FINANCE_API_PORT` if needed. The stop script stops the watcher, dashboard, and API processes (and any stray copies of those services) after matching their command lines to the finance modules, so unrelated Python processes are never killed. On Linux/macOS the three services log to `local_data/logs/watcher.log`, `local_data/logs/dashboard.log`, and `local_data/logs/api.log`.

### App PIN

The API requires a PIN to issue a session token. Resolution order:

1. `--pin 1234` passed to `scripts.mobile_api` (4 to 12 digits).
2. The `FINANCE_APP_PIN` environment variable.
3. An auto-generated 6-digit PIN stored in `local_data/mobile_access.json` (created on first start, mode `0600`, reused afterwards).

The startup log prints the PIN source and the PIN file location (on Linux/macOS that is `local_data/logs/api.log`). The PIN file is inside the git-ignored `local_data` folder; keep it private. `mobile_access.json` is only for the app API, not your bank credentials. Active app sessions are saved hashed in `local_data/mobile_sessions.json` so they survive desktop restarts.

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

## Connect the phone

The phone and laptop must be able to reach each other. Tailscale is recommended because it encrypts traffic between your devices and works away from home. Home Wi-Fi also works while you are on the same network.

### Option A: Tailscale (recommended)

1. Install Tailscale on the laptop and on the Android phone and sign both into the same tailnet.
2. Start the local stack (`start-local.ps1` on Windows, `start-local.sh` on Linux/macOS). The script prints detected non-loopback IPv4 addresses such as `http://100.x.y.z:8502`.
3. On the laptop, `tailscale ip -4` shows the Tailscale address if you need it.
4. Allow the API through the firewall: on Windows, allow it when prompted (private networks / Tailscale interface only); on Linux/macOS, allow TCP `8502` if a firewall such as ufw, firewalld, or pf is enabled.
5. In the app, enter `http://100.x.y.z:8502` as the server address and the app PIN.

The app allows cleartext HTTP because the Tailscale tunnel already encrypts transport and the API never leaves your devices. Do not port-forward the API to the public internet.

Alternative: keep the API bound to loopback with `$env:FINANCE_API_HOST = '127.0.0.1'` and use Tailscale Serve to terminate HTTPS for port 8502 (`tailscale serve --bg 8502`; see `tailscale serve --help` for your version). Use the resulting `https://<machine>.<tailnet>.ts.net` URL as the server address. The app accepts `http://` and `https://` addresses.

### Option B: Home Wi-Fi

Use the laptop's Wi-Fi IPv4 address with port `8502`, for example `http://192.168.1.20:8502`, and allow Python through the firewall on private networks (Windows Firewall on Windows). Only do this on a network you trust.

Check that the API is up from another device with `http://<laptop-ip>:8502/api/ping` (or from the laptop with `http://127.0.0.1:8502/api/ping`).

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

On first launch, enter the desktop API address and PIN. After that the app opens straight into its full local copy — transactions, imports, accounts/currencies, pending changes and queued uploads — even when the laptop is off or the session needs renewing.

| Tab | What it does |
| --- | --- |
| **Dashboard** | Local totals for the chosen currency/account filters: income, expenses, net, transaction count, a 12-month cash-flow bar chart, top spending categories with shares, and the 50 most recent transactions. Pending, sent, and failed phone entries appear here with status pills. A sync card shows the last sync time and sync/sign-in state, with **Sync** or **Sign in**. |
| **Add** | Offline-first expense/income entry with amount, description, account suggestions, date picker, optional category and counterparty. Entries are saved to the phone immediately and queued for the desktop. The queue is listed below the form with cancel/discard actions. |
| **Upload** | Pick a CSV or PDF statement from the phone, choose an account, and save it to the app's private pending uploads. Files are sent to the desktop `accounts\<account>\` folder when reachable. The tab also lists waiting/failed uploads and the 15 most recent desktop imports with status. |
| **Settings** | Shows the server URL, household, session expiry, last sync, error details, **Sync now**, **Sign in** / **Sign in again** (opens a sign-in dialog over cached data), and **Disconnect & erase local data** (with confirmation). |

Behavior details:

- **Whole ledger on the phone:** every successful sync replaces the on-device Room snapshot with a full copy of transactions, imports, and accounts/currencies. Dashboard, Add, Upload, and Settings all read from the phone, so the full app works with no connection. A failed or skipped sync never clears or replaces the last synced snapshot.
- **Offline-first:** adding a transaction or picking a statement works with no connection; changes wait in the phone's queue.
- **Watcher latency:** after a transaction or upload is accepted by the desktop API, the watcher imports it within about 10 seconds. The app automatically runs follow-up syncs (at roughly 11, 22, and 33 seconds) so the confirmed rows replace the pending ones without manual refreshing.
- **Periodic sync:** WorkManager runs a background sync about every 15 minutes while online, plus an immediate one-off sync when you queue something. While the app is open and in the foreground it also syncs every 60 seconds. Opening or resuming the app triggers a sync (throttled to once per 5 seconds), and **Sync** runs one immediately.
- **Failed items:** if the desktop rejects an entry or statement (validation error, unsupported file, too large), the item is marked failed with the reason and is not retried automatically. Discard it or fix the issue and add it again. Network outages leave items queued for the next sync.
- **Session expiry / no sync:** if the token expires, the desktop returns 401, or the desktop is unreachable, the app keeps showing the last synced copy and your queued changes. It clears an expired token and shows a **Sign in** prompt on the Dashboard and Settings. Signing in opens a dialog over the cached data (desktop URL and PIN) without erasing anything; queued entries sync after sign-in. Onboarding only appears on a fresh install or after **Disconnect & erase local data**.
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
| `GET /api/ping` | no | - | `200 {"service":"personal-finance-tracker","api_version":1,"server_time":"..."}` |
| `POST /api/login` | no | `{"pin":"1234"}` | `200 {"token","expires_at","server_time","household_id","default_currency","api_version"}`; `401 invalid_pin`; `429 rate_limited` with `Retry-After` |
| `POST /api/logout` | yes | - | `200 {"status":"ok"}` (revokes the token) |
| `GET /api/sync` | yes | - | `200` full snapshot: `household_id`, `default_currency`, `initialized`, `accounts`, `currencies`, `transactions[]`, `imports[]`; `503 database_busy` if DuckDB is locked |
| `POST /api/transactions` | yes | `{"transaction_id":"<uuid>"?,"date":"YYYY-MM-DD","description","amount","type":"expense"\|"income","account","currency","category"?, "counterparty"?}` | `202 {"status":"queued","transaction_id","account_id","amount","currency","message"}` (`invalid_transaction_id` for a malformed ID) |
| `POST /api/upload` | yes | multipart form fields `account`, `file` (`.csv` or `.pdf`) | `201 {"status":"queued","account_id","file_name","size_bytes","message"}`; `413 file_too_large` above 25 MB by default |

Validation errors return `400` with `{"error":"code","message":"..."}`. Session tokens last 30 days by default and are saved as SHA-256 hashes in `local_data/mobile_sessions.json`, so restarting the API keeps the tablet signed in. Logging out, changing the PIN, or deleting that file invalidates saved sessions. Failed logins are rate-limited per client address (8 failures per 5 minutes by default). API responses send `Cache-Control: no-store` and basic security headers.

Example from PowerShell:

```powershell
$login = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8502/api/login `
  -ContentType 'application/json' -Body '{"pin":"123456"}'
$headers = @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Uri http://127.0.0.1:8502/api/sync -Headers $headers
```

## Security and privacy

- Data stays on the phone and the laptop. There is no cloud dependency, analytics, or third-party service.
- The app's manifest sets `allowBackup="false"` and allows cleartext traffic so it can talk to the local/Tailscale API. Use Tailscale or a trusted home network; never expose port `8502` to the internet.
- The PIN is never stored on the phone. The session token is stored in app-private DataStore and replaced on each sign-in. The API stores only SHA-256 hashes of active tokens with their expiry in `local_data/mobile_sessions.json` (mode `0600`); signing out, changing the PIN, or disconnecting clears sessions.
- Statement files picked on the phone are copied into app-private storage (`filesDir/pending_uploads`) and deleted after the desktop accepts them (or when you discard/erase). The desktop copy lives in `local_data/accounts` and is covered by your normal `local_data` backups.
- Anyone with access to the laptop's `local_data` folder can read the PIN file and data; protect the laptop account and back up `local_data` appropriately.

## Testing the desktop side

```powershell
.\.venv-local\Scripts\python.exe -m unittest scripts.test_local_ingestion scripts.test_mobile_api -v
```

```bash
./.venv-local/bin/python -m unittest scripts.test_local_ingestion scripts.test_mobile_api -v
```

`scripts/test_mobile_api.py` covers login/rate limiting/PIN file handling, auth enforcement, snapshot construction (including household filtering), transaction validation and watcher import, upload safety (path traversal names, collision-safe naming, size limits, cleanup), and error responses. `scripts/test_local_ingestion.py` includes manual-entry drain, upsert, quarantine, and rule recategorization tests.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| App says it can't reach the desktop app | Laptop is awake, the start script (`start-local.ps1` / `start-local.sh`) is running, both devices are on Tailscale or the same Wi-Fi, the firewall allows Python on that network, and the URL includes `http://` and `:8502`. Test `/api/ping` from the phone browser. |
| "Incorrect PIN" | Use the PIN printed in the API log or in `local_data/mobile_access.json` (unless `FINANCE_APP_PIN`/`--pin` overrides it). Wait 5 minutes if you hit the rate limit. |
| Sign-in keeps asking for PIN after API restart | Sessions are saved in `local_data/mobile_sessions.json` and survive restarts. If that file was deleted, the PIN changed, or 30 days passed, sign in again with the PIN. |
| Entry stays "Waiting to sync" | Desktop unreachable or watcher not running: check the Dashboard sync card error and ensure the watcher process is alive. Queued items are retried on the next sync. |
| Entry shows "Failed" | The desktop API rejected it (for example an invalid amount or unsupported file). Read the reason shown under the item, discard it, and re-add with corrected details. |
| Upload shows "Waiting to upload" after being accepted | The API accepted the file and it is waiting in the desktop `accounts` folder for the watcher; follow-up syncs will show the import in "Recent desktop imports". |
| Upload failed with "Only CSV and PDF statements are supported" | The file name must end in `.csv` or `.pdf`; re-pick the correct file. Files over 25 MB are rejected. |
| Session expired banner | The token lifetime elapsed (30 days), the PIN changed, or the token was revoked. The app stays on your cached data; tap **Sign in**, enter the PIN, and syncing resumes without erasing anything. |
| App shows cached data without syncing | The desktop is off/unreachable, the session expired, or the phone is offline. Check the Dashboard sync card for the reason. The latest synced copy stays usable; sync resumes automatically when reachable or after signing in. |
| Watcher stopped importing | Run the stop script (`stop-local.ps1` / `stop-local.sh`) then the start script, and check the API log (on Linux/macOS `local_data/logs/api.log`). Invalid manual entries are quarantined next to the queue as `*.json.invalid`. |
