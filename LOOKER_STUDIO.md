# Looker Studio report specification

Connect Looker Studio directly to the curated BigQuery tables in `finance_marts`. Do not connect report charts to raw tables or the capture Sheet.

## Report controls

Add these controls at report level:

- date range on `report_month` or `transaction_date`
- `household_id`
- `currency`
- optional `account_name`, `category_name`, and `transaction_type`

For a single-household report, apply a fixed `household_id` filter and hide that control.

## Page 1 — Overview

Data source: `mart_finance_overview`

Scorecards:

- Income: `SUM(income_amount)`
- Expenses: `SUM(expense_amount)`
- Net cash flow: `SUM(net_cashflow_amount)`
- Savings rate: `SUM(net_cashflow_amount) / SUM(income_amount)`
- Latest net worth: use `net_worth` with the report date narrowed to the latest month
- Budget remaining: `SUM(budget_remaining_amount)`

Charts:

- time series: income, expenses, and net cash flow by `report_month`
- time series: net worth by `report_month`
- scorecard: count of over-budget categories

## Page 2 — Budget

Data source: `mart_budget_vs_actual`

- grouped bar chart: budget and actual by `category_name`
- table: category, budget, actual, remaining, budget-used ratio, status
- conditional colours: green `on_track`, amber `unbudgeted`, red `over_budget`
- date control should use `budget_month`

## Page 3 — Transactions

Data source: `fct_transactions`

- searchable table: date, account, description, counterparty, category, type, amount
- bar chart: expense amount by category
- bar chart: expense amount by account
- exclude transfers from cash-flow charts, but keep them in the drill-through table

## Page 4 — Net worth

Data source: `mart_net_worth`

- time series: `net_worth` by `snapshot_date`
- stacked bars: `total_assets` and `total_liabilities`
- scorecards: latest assets, liabilities, and net worth

## Page 5 — Imports

Data source: `mart_ingestion_status`

- scorecards: processed files, needs-review files, and imported transaction count
- table: completed time, file name, status, parser, transaction count, error code, and error message
- filter: status
- conditional colours: green `processed`, blue `duplicate`, red `needs_review`

## BigQuery cost controls

- prefer report filters that include the partition date
- connect to tables or views rather than broad custom queries
- keep auto-refresh conservative for a daily pipeline
- set project-level BigQuery query quotas or budgets before sharing widely
