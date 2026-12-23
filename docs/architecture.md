# Architecture decisions

## Why BigQuery

BigQuery is the system of record for analytics because it is managed, serverless, SQL-native, and integrates directly with Dataform, Looker Studio, and Connected Sheets. It avoids operating a database server while still providing durable tables, IAM, audit logs, partitioning, clustering, and API ingestion.

This is an analytical system, not a payments system. It must never hold online-banking passwords, card CVVs, or full account numbers.

## Why Dataform

Transformation logic belongs in version control, outside dashboards. Dataform supplies dependency management, incremental tables, assertions, documentation, scheduling, and a compiled dependency graph over BigQuery SQL.

## Why Looker Studio first

Looker Studio is the lowest-friction Google-native visualisation option for a personal or household deployment. If governed semantic modelling, embedded analytics, or large-team administration later becomes important, the marts are already suitable for Looker.

## Data contracts

### Transactions

- Input amounts are always positive.
- `transaction_type` is one of `income`, `expense`, or `transfer`.
- Staging derives `signed_amount`: income is positive, expense is negative, and transfers are zero for cash-flow reporting.
- `transaction_id` is globally unique and stable across retries.
- `household_id` is mandatory on every record.

### Budgets

- Budgets are monthly and category-specific.
- `budget_month` is the first calendar day of the month.
- Only expense categories should receive positive budget amounts.

### Balance snapshots

- Asset balances are positive.
- Liability balances are also entered as positive amounts; the mart subtracts them.
- One snapshot per account and date is allowed.

## Scaling path

1. Start with the Drive inbox and generic CSV/PDF parsers.
2. Add fixture-tested institution-specific parsers as statements appear in `Needs Review`.
3. Add OCR only when scanned PDFs are a demonstrated requirement.
4. Replace five-minute polling with Drive change notifications if latency or volume requires it.
5. Add authorized views or row access policies before hosting multiple unrelated households.
