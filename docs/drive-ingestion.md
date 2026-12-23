# Drive ingestion operating guide

## Folder contract

Create one private parent folder with these direct children:

```text
Personal Finance Imports/
  Inbox/
  Processed/
  Needs Review/
```

The Cloud Run service account must be an Editor on the parent folder. Do not share these folders publicly. A service account cannot own Drive files, so you remain the owner and the processor only receives access to this folder tree.

In Google Cloud, the processor receives BigQuery Job User on the project and BigQuery Data Editor only on the `finance_raw` dataset. It receives no editor access to the wider project or curated reporting datasets.

The ID for a folder is the value after `/folders/` in its Drive URL.

## Processing contract

Every five minutes, the service:

1. Lists up to 20 oldest files in `Inbox`.
2. Rejects files larger than 25 MB.
3. Downloads the file and calculates a SHA-256 content hash.
4. Detects a previously processed copy before parsing.
5. Parses the complete file atomically. If any transaction-like row is ambiguous, none of the file is loaded.
6. Uses a BigQuery batch-load job to append canonical transactions.
7. Writes a file-level audit event to `finance_raw.ingestion_files`.
8. Moves the source file to `Processed` or `Needs Review`.

Unexpected infrastructure failures leave the file in `Inbox` so Cloud Scheduler can retry it. Parser failures are considered permanent until a parser is improved, so those files are moved to `Needs Review`.

## Supported CSV shapes

Header names are case-insensitive and underscores are treated as spaces. A file needs:

- a date column such as `Date`, `Transaction Date`, `Posted Date`, or `Value Date`
- either one signed `Amount` column, or separate `Debit` and `Credit` columns
- preferably a description column such as `Description`, `Details`, `Narrative`, or `Merchant`

With a single amount column, negative values are expenses and positive values are income unless a transaction-type column explicitly says otherwise. With separate debit and credit columns, debit is expense and credit is income.

The deployment defaults to account `everyday` and currency `AUD`. CSV `Account` and `Currency` columns override those defaults.

## PDF safety policy

PDF statements have no universal data contract. The generic parser first looks for an extractable table with recognisable headers. Its fallback accepts text lines only when the amount has an explicit sign, parentheses, or a `CR`/`DR` marker. It does not guess whether an unsigned number is income or expense.

These files go to `Needs Review`:

- scanned/image-only PDFs that need OCR
- password-protected PDFs
- PDFs whose columns cannot be classified reliably
- files containing transaction-like rows that only partially parse
- unsupported formats

Once representative statements are available, add an institution-specific parser and regression fixture before reprocessing the rejected files.

## Reprocessing a rejected file

1. Inspect `finance_marts.mart_ingestion_status` for its `error_code` and `error_message`.
2. Correct the CSV, export a text-based statement, or add a tested parser profile.
3. Move the file from `Needs Review` back to `Inbox`.

A previously failed content hash is allowed to run again. A previously successful content hash is treated as a duplicate and moved to `Processed` without adding transactions.

## Cost controls

The service uses one Cloud Scheduler job, a scale-to-zero Cloud Run service, and BigQuery batch loads. This is designed to remain inside the normal free allowances at personal-finance volume.

For additional protection:

- keep Cloud Run minimum instances at zero and maximum instances at one
- keep the 25 MB file-size limit
- set a project-level BigQuery custom query quota below the monthly free allowance
- add billing alerts at A$1 and A$5
- do not enable Document AI, Dataflow, Looker Studio Pro, or paid OCR by default

Billing budgets alert but do not stop usage. BigQuery custom query quotas are the hard control for on-demand query bytes.
