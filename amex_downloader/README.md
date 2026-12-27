# Amex AU CSV downloader

This uses a dedicated Playwright Chromium profile to sign in and replay the export clicks you record once. It saves CSVs in `amex_statements/csv/` and skips identical downloads by content hash. It does not bypass MFA. Amex can require manual sign-in again, and its site may change.

## Install on Windows

From the `finances` folder in PowerShell, run

```powershell
Set-Location .\amex_downloader
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

Edit `credentials.json` with your Amex user ID and password. JSON backslashes and quotes must be escaped. This file contains plaintext secrets. It is excluded from Git, but your workspace is under OneDrive, which may sync it. To use a private local file instead, set `AMEX_CREDENTIALS_FILE` to its full path in the environment used to run the script. The browser profile, including session cookies, is stored under `%LOCALAPPDATA%\AmexAUDownloader\browser`.

## Record and run

```powershell
.\.venv\Scripts\python.exe download.py --setup
```

Complete sign-in and any verification in the browser. Navigate to the dashboard, then press Enter in PowerShell. In the browser, navigate to transaction history, choose the date range and CSV format, and download the CSV. Setup records clicks and standard dropdown selections until the download starts. Start on the dashboard and use only navigation and export controls while recording. Text entry, custom date pickers and new-tab workflows are not recorded. Choose a rolling date range if the site offers one; otherwise recorded dates may be fixed or fail on replay. The saved `recipe.json` contains the start URL and selectors, and is excluded from Git.

Then run

```powershell
.\.venv\Scripts\python.exe download.py
```

For a visible browser during troubleshooting, add `--headed`. If verification is needed, run `download.py --login` and complete it manually to refresh the session without rerecording. Run `--setup` again if controls change. The script exits with a nonzero status on failure. The site’s terms apply to automated access.

## Scheduling

In Windows Task Scheduler, create a task with the full path to `amex_downloader\.venv\Scripts\python.exe` as the program, `download.py` as the argument, and the full path to `amex_downloader` as the start-in directory. Run it as your Windows user. Scheduled runs cannot complete MFA; check the task result and rerun setup when necessary. Avoid overlapping runs because the browser profile is exclusive.
