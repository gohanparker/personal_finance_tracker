# Personal Finance Data Platform

## No-cost local edition

The tracker can run entirely on this computer using a local source-of-truth folder, DuckDB, and a local dashboard. Files stay in the folder: additions and changes are imported, while deletions remove the corresponding transactions. It can also sync Up Bank transactions through Up's free personal API, optionally keeping a private Up snapshot in Google Drive so another computer can load the same Up data. Statements, manual entries, and all other data stay local. It requires no paid services or cloud billing. New here? Follow [QUICKSTART.md](QUICKSTART.md) for setup, startup commands, Up token instructions, and the optional Google Drive setup. For the full guide, see [LOCAL_SETUP.md](LOCAL_SETUP.md).

An optional native Android app keeps its own local database on your phone and syncs with this desktop tracker through a local JSON API (no cloud services). Its source is in the adjacent `personal_finance_tracker_android` repository. See [MOBILE_APP.md](MOBILE_APP.md) for the desktop API, Tailscale/Wi-Fi connection, and APK build/install steps.

The Google Cloud architecture below remains available as the future hosted scaling path.

A scalable, Google-native personal finance tracker built around:

- **Google Drive** as a drag-and-drop landing area for bank CSV and PDF files
- **Cloud Run + Cloud Scheduler** for automatic file detection and safe parsing
- **BigQuery** as the dedicated analytical database and source of truth
- **Dataform** for versioned SQL transformations, dependencies, documentation, and data-quality assertions
- **Looker Studio** for interactive dashboards

Google Sheets remains available for optional manual entries. Reporting never reads directly from Drive or editable cells.

## Architecture

```mermaid
flowchart LR
  A["Drag files into Drive Inbox"] --> B["Cloud Scheduler every 5 minutes"]
  B --> C["Private Cloud Run parser"]
  C -->|"Valid CSV or PDF"| D["Drive Processed"]
  C -->|"Unknown or ambiguous"| E["Drive Needs Review"]
  C -->|"Free batch load"| F["BigQuery finance_raw"]
  F --> G["Dataform staging and marts"]
  G --> H["Looker Studio"]
  G --> I["Data-quality assertions"]
```

## Repository layout

```text
workflow_settings.yaml       Dataform project settings template
scripts/                     Deployment helpers, local tracker/API, and Google Apps Script client
Dockerfile                   Cloud Run ingestion-service image
requirements.txt             Pinned ingestion-service dependencies
requirements-local.txt       Local tracker, dashboard, and phone API dependencies
sql/bootstrap.sql            BigQuery datasets and raw tables
sql/dataform_*               Dataform sources, transforms, marts, and assertions
docs/                        Architecture notes
LOOKER_STUDIO.md              Dashboard specification
```

The Android client is maintained separately in the adjacent `personal_finance_tracker_android` repository.

## Data layers

| Layer | BigQuery dataset | Purpose |
|---|---|---|
| Raw | `finance_raw` | Append-oriented source records and reference inputs |
| Staging | `finance_staging` | Typed, cleaned, deduplicated records |
| Marts | `finance_marts` | Dashboard-ready cash flow, budget, and net-worth models |
| Assertions | `finance_assertions` | Dataform test results |

All business tables include `household_id`, so one deployment can support a person, a couple, or multiple isolated households.

## 1. Bootstrap BigQuery

Prerequisites:

- A Google Cloud project with billing enabled
- Google Cloud CLI with `gcloud` and `bq`
- Permission to enable APIs, create BigQuery datasets, and run query jobs

From PowerShell:

```powershell
.\scripts\deploy.ps1 -ProjectId "your-gcp-project" -Location "australia-southeast1" -HouseholdId "home"
```

The location defaults to Sydney. BigQuery dataset locations cannot be changed after creation, so choose deliberately. Deployment also seeds starter categories and an `everyday` account for the selected household ID.

## 2. Deploy the Drive ingestion service

Create a private Google Drive parent folder named `Personal Finance Imports`, with three child folders:

- `Inbox`
- `Processed`
- `Needs Review`

Copy each child folder ID from its Drive URL, then run:

```powershell
.\scripts\deploy-ingestion.ps1 `
  -ProjectId "your-gcp-project" `
  -DriveInboxFolderId "inbox-folder-id" `
  -DriveProcessedFolderId "processed-folder-id" `
  -DriveReviewFolderId "review-folder-id"
```

The script deploys a private, scale-to-zero Cloud Run service and one five-minute Cloud Scheduler job. At the end it prints a service-account email address. Share the `Personal Finance Imports` parent folder with that address as **Editor**.

Drop a CSV or PDF into `Inbox`. Valid files are loaded through free BigQuery batch jobs and moved to `Processed`; unsupported or ambiguous files are recorded in `finance_raw.ingestion_files` and moved to `Needs Review`. Content hashes and deterministic transaction IDs make retries safe.

Generic CSV layouts are supported when they contain a date plus either an amount or debit/credit columns. Australian American Express card statements have a dedicated totals-reconciled parser; other text-based PDFs are handled conservatively. Scanned, encrypted, or unfamiliar PDF layouts go to `Needs Review` rather than creating unreliable transactions. See [docs/drive-ingestion.md](docs/drive-ingestion.md) for the complete operating guide.

## 3. Configure Dataform

1. Prepare a standard Dataform repository directory:

   ```powershell
   .\scripts\prepare-dataform.ps1 -Destination "C:\work\personal-finance-dataform" -ProjectId "your-gcp-project"
   ```

2. Create a Dataform repository in the same Google Cloud project and region.
3. Connect the prepared directory through Git, or copy its `workflow_settings.yaml` and `definitions/` content into a Dataform workspace.
4. Give the Dataform service account BigQuery Job User on the project, Data Viewer on `finance_raw`, and Data Editor on `finance_staging`, `finance_marts`, and `finance_assertions`.
5. Compile the workspace, run it once, then create a release configuration from `main` and a daily workflow configuration.

The workflow produces:

- `finance_staging.stg_transactions`
- `finance_marts.fct_transactions`
- `finance_marts.mart_monthly_cashflow`
- `finance_marts.mart_budget_vs_actual`
- `finance_marts.mart_net_worth`
- `finance_marts.mart_finance_overview`

## 4. Configure the optional Google Sheet capture app

1. Create a Google Sheet and add a tab named `Transactions`.
2. Paste the header row from `scripts/transaction_headers.csv` into row 1.
3. Open **Extensions → Apps Script** and add `scripts/Code.gs` and `scripts/appsscript.json`.
4. In Apps Script, associate the script with the same standard Google Cloud project, then enable the **BigQuery advanced service**.
5. Add script properties:

   - `GCP_PROJECT_ID`: your project ID
   - `BQ_DATASET_ID`: `finance_raw`
   - `BQ_TABLE_ID`: `transactions`
   - `HOUSEHOLD_ID`: a stable ID such as `home`

6. Reload the Sheet and use **Finance Tracker → Sync unsynced rows**.

The person authorising the Apps Script needs permission to append rows to `finance_raw.transactions`; grant BigQuery Data Editor on `finance_raw`, not project-wide administrator access.

The sync is idempotent at the application level: each row gets a UUID `transaction_id`, which Dataform also asserts is unique.

For Google Forms, link a form to the same workbook and map its response columns to the `Transactions` tab. Keep the BigQuery sync tab as the controlled schema boundary.

## 5. Build the Looker Studio report

Use the native BigQuery connector and add these data sources:

- `finance_marts.mart_finance_overview` for scorecards and monthly trends
- `finance_marts.mart_budget_vs_actual` for category budget reporting
- `finance_marts.mart_net_worth` for the net-worth trend
- `finance_marts.fct_transactions` for drill-through tables
- `finance_marts.mart_ingestion_status` for processed and review-file monitoring

The exact report layout and calculated-field guidance is in [LOOKER_STUDIO.md](LOOKER_STUDIO.md).

For viewer-owned credentials, report viewers need BigQuery Data Viewer on `finance_marts` and permission to run BigQuery jobs in the billing project. Avoid granting report users access to `finance_raw`.

## Operating model

- **Ingestion:** Drive is checked every five minutes; accepted files use free BigQuery batch loads.
- **Transformation:** daily Dataform run, plus manual runs after a bulk import.
- **Visualisation:** Looker Studio reads marts only.
- **Recovery:** raw records are retained; curated tables can be rebuilt from Dataform.
- **Security:** never store online-banking passwords, card CVVs, or unredacted identity documents. Restrict the Drive folder and report sharing.

## Production hardening

Before exposing the platform to additional users:

- add row-level or authorized-view isolation by `household_id`
- add fixture-tested bank-specific parsers as sample statements become available
- add OCR only if scanned statements are required
- enable Cloud Logging alerts for Dataform failures
- add separate development and production Dataform release configurations
