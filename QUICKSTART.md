# Quick start

Get the local finance tracker running in a few minutes. App settings and credentials stay in the gitignored `local_data/` folder; the database defaults there and can be synchronized with another disk. When you optionally connect Google Drive, only your Up Bank snapshot is stored in your private Drive folder so another computer can load the same Up data.

## 1. Install once

Run from the repository root.

Linux/macOS:

```bash
./scripts/setup-local.sh
```

Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup-local.ps1
```

## 2. Connect Up Bank (optional)

You can skip this step and still use statement files and manual entries. To sync Up Bank automatically:

1. In the Up app, open **Data sharing → Personal Access Token** (or visit <https://api.up.com.au>) and generate a token.
2. Save only the token into `local_data/up_api_token`. Do not share it or add it to Git. `local_data/` is already gitignored.

Linux/macOS:

```bash
install -m 600 /dev/null local_data/up_api_token
# Open local_data/up_api_token in an editor, paste the token, and save.
```

Or save it without echoing it into the terminal or shell history:

```bash
install -m 600 /dev/null local_data/up_api_token
read -rsp "Paste Up token: " UP_TOKEN && printf '%s\n' "$UP_TOKEN" > local_data/up_api_token && unset UP_TOKEN
```

Windows PowerShell: create `local_data\up_api_token` in Notepad or another editor and paste the token, for example:

```powershell
notepad local_data\up_api_token
```

Verify the token (this only contacts Up and does not write to the database):

```bash
./.venv-local/bin/python -m scripts.up_bank ping
```

```powershell
.\.venv-local\Scripts\python.exe -m scripts.up_bank ping
```

Optional: import Up transactions immediately before starting the stack:

```bash
./.venv-local/bin/python -m scripts.up_bank sync
```

```powershell
.\.venv-local\Scripts\python.exe -m scripts.up_bank sync
```

When the stack is running, its watcher syncs Up automatically at startup and every 5 minutes, so you do not need to run `sync` manually. Do not run `sync` while the stack is running, because DuckDB allows only one writing process at a time.

Instead of a token file, you can also use the `UP_API_TOKEN` environment variable, point `UP_API_TOKEN_FILE` at a token file, or pass `--token-file PATH` to `ping` or `sync`. If you replace or revoke a token, update the saved file and restart the stack.

## 3. Connect Google Drive for Up data (optional)

Google Drive keeps a JSON snapshot of your Up transactions (`up_transactions.json`) in a private Drive folder named `Personal Finance Tracker`. Every time you open the desktop app, it loads the Drive snapshot, fetches the latest Up data when an Up token is configured, then updates the Drive snapshot. On another computer, run `setup` with the same Google account and the tracker finds the same folder and Up data. Bank statements and manual entries stay only on the local computer.

Google Drive setup is free but has a one-time Google Cloud step that you complete in your browser:

1. Visit <https://console.cloud.google.com/>, create or select a project, and enable **Google Drive API** under **APIs & Services → Library**. No billing account is needed.
2. Configure **APIs & Services → OAuth consent screen** for your own use (External with your Google account added as a test user is fine; Internal works for a Workspace account).
3. Under **APIs & Services → Credentials**, choose **Create credentials → OAuth client ID → Desktop app**, create it, and download the JSON client file. Save it as `local_data/credentials/google-oauth-client.json`. Keep this file private; `local_data/` is gitignored.
4. Authorize the tracker from the repository root. A browser window opens for Google sign-in and consent:

   Linux/macOS:

   ```bash
   ./.venv-local/bin/python -m scripts.google_drive setup
   ```

   Windows PowerShell:

   ```powershell
   .\.venv-local\Scripts\python.exe -m scripts.google_drive setup
   ```

   This creates or reuses the `Personal Finance Tracker` folder and saves `local_data/google-drive.json` and `local_data/credentials/google-drive-token.json`. Use `--folder-name "My Finance"` to pick a different folder name, or `--no-browser` to write the authorization URL to `local_data/credentials/google-drive-authorization-url.txt` instead of opening a browser.

Check the connection at any time:

```bash
./.venv-local/bin/python -m scripts.google_drive status
```

If your Google OAuth app is in testing mode, Google may expire the saved authorization after 7 days; rerun `scripts.google_drive setup` if sync reports an expired token. To connect a second computer, run the same setup step there with the same Desktop OAuth client file from the same Google Cloud project and sign in with the same Google account. That computer does not need an Up token if you only want it to read Up data from Drive.

Once configured, opening the desktop app runs the Up/Drive sync automatically, and the watcher continues syncing periodically. The dashboard sidebar shows whether Up rows came from Google Drive, and falls back to the local Up mirror with a warning if Drive is offline.

## 4. Start the tracker

Linux/macOS:

```bash
./startup/start-local.sh
```

Windows PowerShell (or double-click `startup\start-local.bat`):

```powershell
powershell -ExecutionPolicy Bypass -File .\startup\start-local.ps1
```

Any OS with Python 3.11+ (add `--no-browser` to skip opening the dashboard automatically):

```bash
python scripts/start_local.py
```

The launcher runs the folder watcher, dashboard, and optional phone API in the current terminal. Keep the terminal open. The dashboard opens at <http://127.0.0.1:8501>; on first launch, create a username and password (12+ characters). The account and Android sessions live in the shared DuckDB file, so computers sync the same login through the configured Stash database.

If Up Bank is configured, the dashboard sidebar shows the last sync time or any sync error. Logs are written to `local_data/logs/`.

## 5. Stop the tracker

Press `Ctrl+C` in the terminal running the stack, or run:

```bash
./startup/stop-local.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File .\startup\stop-local.ps1
```

## Next steps

- **Overview** opens on **Last week** by default each time you sign in; use the quick ranges, **All dates**, or the custom date picker to update its metrics, charts, and drilldown. Click a spending category bar to see its transactions; drag across cells to see a running sum of the selected **amount** cells; edit the **Category** column to reassign that vendor's transactions. Choose **New category…** there to create one (for example `Pet Care` becomes `pet_care`).
- Add bank statements by dropping CSV/PDF files into `local_data/accounts/<account>/`.
- See [LOCAL_SETUP.md](LOCAL_SETUP.md) for account folders, categories, backups, Google Sheets export, Google Drive sync, and the full Up Bank sync details.
- See [MOBILE_APP.md](MOBILE_APP.md) for the Android app and phone API.
