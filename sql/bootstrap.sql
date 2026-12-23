-- Replace placeholders through scripts/deploy.ps1. Uses GoogleSQL.

CREATE SCHEMA IF NOT EXISTS `__PROJECT_ID__.finance_raw`
OPTIONS(location = "__LOCATION__", description = "Append-oriented finance source data");

CREATE SCHEMA IF NOT EXISTS `__PROJECT_ID__.finance_staging`
OPTIONS(location = "__LOCATION__", description = "Cleaned and deduplicated finance data");

CREATE SCHEMA IF NOT EXISTS `__PROJECT_ID__.finance_marts`
OPTIONS(location = "__LOCATION__", description = "Dashboard-ready personal finance marts");

CREATE SCHEMA IF NOT EXISTS `__PROJECT_ID__.finance_assertions`
OPTIONS(location = "__LOCATION__", description = "Dataform assertion outputs");

CREATE TABLE IF NOT EXISTS `__PROJECT_ID__.finance_raw.transactions` (
  transaction_id STRING NOT NULL OPTIONS(description = "Stable UUID assigned by the ingestion client"),
  household_id STRING NOT NULL OPTIONS(description = "Tenant boundary for a person or household"),
  account_id STRING NOT NULL OPTIONS(description = "Stable friendly account identifier"),
  transaction_date DATE NOT NULL,
  description STRING,
  counterparty STRING,
  category_input STRING,
  transaction_type STRING NOT NULL OPTIONS(description = "income, expense, or transfer"),
  amount NUMERIC NOT NULL OPTIONS(description = "Positive amount in transaction currency"),
  currency STRING NOT NULL,
  status STRING NOT NULL OPTIONS(description = "posted or pending"),
  source_system STRING NOT NULL,
  source_record_id STRING,
  source_file_uri STRING,
  notes STRING,
  loaded_at TIMESTAMP NOT NULL,
  source_payload JSON
)
PARTITION BY DATE_TRUNC(transaction_date, MONTH)
CLUSTER BY household_id, account_id, transaction_type
OPTIONS(
  description = "Canonical raw transaction records. Append-oriented and deduplicated downstream.",
  require_partition_filter = FALSE
);

CREATE TABLE IF NOT EXISTS `__PROJECT_ID__.finance_raw.ingestion_files` (
  ingestion_id STRING NOT NULL OPTIONS(description = "Unique processing-attempt identifier"),
  household_id STRING NOT NULL,
  drive_file_id STRING NOT NULL,
  file_name STRING NOT NULL,
  mime_type STRING,
  file_size_bytes INT64,
  file_sha256 STRING OPTIONS(description = "Content hash used for duplicate detection"),
  status STRING NOT NULL OPTIONS(description = "processed, duplicate, or needs_review"),
  parser STRING,
  transaction_count INT64 NOT NULL,
  error_code STRING,
  error_message STRING,
  source_created_at TIMESTAMP,
  started_at TIMESTAMP NOT NULL,
  completed_at TIMESTAMP NOT NULL
)
PARTITION BY DATE(started_at)
CLUSTER BY household_id, status, file_sha256
OPTIONS(description = "Audit history for files collected from the Google Drive inbox");

CREATE TABLE IF NOT EXISTS `__PROJECT_ID__.finance_raw.accounts` (
  household_id STRING NOT NULL,
  account_id STRING NOT NULL,
  account_name STRING NOT NULL,
  account_type STRING NOT NULL OPTIONS(description = "cash, savings, credit_card, investment, superannuation, loan, mortgage, property, or other"),
  currency STRING NOT NULL,
  institution STRING,
  is_active BOOL NOT NULL,
  updated_at TIMESTAMP NOT NULL
)
CLUSTER BY household_id, account_id;

CREATE TABLE IF NOT EXISTS `__PROJECT_ID__.finance_raw.categories` (
  household_id STRING NOT NULL,
  category_id STRING NOT NULL,
  category_name STRING NOT NULL,
  parent_category STRING,
  category_group STRING NOT NULL OPTIONS(description = "income, expense, or transfer"),
  match_pattern STRING OPTIONS(description = "Optional RE2 pattern used for automatic categorisation"),
  priority INT64 OPTIONS(description = "Lower values are matched first"),
  is_active BOOL NOT NULL,
  updated_at TIMESTAMP NOT NULL
)
CLUSTER BY household_id, category_group, category_id;

CREATE TABLE IF NOT EXISTS `__PROJECT_ID__.finance_raw.budgets` (
  household_id STRING NOT NULL,
  budget_month DATE NOT NULL OPTIONS(description = "First calendar day of the budget month"),
  category_id STRING NOT NULL,
  budget_amount NUMERIC NOT NULL,
  currency STRING NOT NULL,
  updated_at TIMESTAMP NOT NULL
)
PARTITION BY budget_month
CLUSTER BY household_id, category_id;

CREATE TABLE IF NOT EXISTS `__PROJECT_ID__.finance_raw.account_balance_snapshots` (
  household_id STRING NOT NULL,
  account_id STRING NOT NULL,
  snapshot_date DATE NOT NULL,
  balance NUMERIC NOT NULL OPTIONS(description = "Positive balance; account type determines asset or liability treatment"),
  currency STRING NOT NULL,
  source_system STRING NOT NULL,
  loaded_at TIMESTAMP NOT NULL
)
PARTITION BY DATE_TRUNC(snapshot_date, MONTH)
CLUSTER BY household_id, account_id;
