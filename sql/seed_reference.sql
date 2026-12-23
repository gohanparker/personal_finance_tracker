-- Idempotent starter reference data. Replace placeholders through scripts/deploy.ps1.

MERGE `__PROJECT_ID__.finance_raw.accounts` AS target
USING (
  SELECT
    '__HOUSEHOLD_ID__' AS household_id,
    'everyday' AS account_id,
    'Everyday Account' AS account_name,
    'cash' AS account_type,
    'AUD' AS currency,
    CAST(NULL AS STRING) AS institution,
    TRUE AS is_active,
    CURRENT_TIMESTAMP() AS updated_at
) AS source
ON target.household_id = source.household_id AND target.account_id = source.account_id
WHEN NOT MATCHED THEN
  INSERT (household_id, account_id, account_name, account_type, currency, institution, is_active, updated_at)
  VALUES (source.household_id, source.account_id, source.account_name, source.account_type, source.currency, source.institution, source.is_active, source.updated_at);

MERGE `__PROJECT_ID__.finance_raw.categories` AS target
USING (
  SELECT
    '__HOUSEHOLD_ID__' AS household_id,
    category_id,
    category_name,
    parent_category,
    category_group,
    CAST(NULL AS STRING) AS match_pattern,
    priority,
    TRUE AS is_active,
    CURRENT_TIMESTAMP() AS updated_at
  FROM UNNEST([
    STRUCT('salary' AS category_id, 'Salary' AS category_name, 'Income' AS parent_category, 'income' AS category_group, 10 AS priority),
    STRUCT('other_income', 'Other Income', 'Income', 'income', 20),
    STRUCT('housing', 'Housing', 'Essentials', 'expense', 100),
    STRUCT('groceries', 'Groceries', 'Essentials', 'expense', 110),
    STRUCT('transport', 'Transport', 'Essentials', 'expense', 120),
    STRUCT('utilities', 'Utilities', 'Essentials', 'expense', 130),
    STRUCT('insurance', 'Insurance', 'Essentials', 'expense', 140),
    STRUCT('healthcare', 'Healthcare', 'Essentials', 'expense', 150),
    STRUCT('dining', 'Dining', 'Lifestyle', 'expense', 200),
    STRUCT('entertainment', 'Entertainment', 'Lifestyle', 'expense', 210),
    STRUCT('shopping', 'Shopping', 'Lifestyle', 'expense', 220),
    STRUCT('travel', 'Travel', 'Lifestyle', 'expense', 230),
    STRUCT('debt_repayment', 'Debt Repayment', 'Financial', 'expense', 300),
    STRUCT('fees', 'Fees', 'Financial', 'expense', 310),
    STRUCT('other', 'Other', 'Other', 'expense', 900),
    STRUCT('uncategorized', 'Uncategorized', 'Other', 'expense', 999)
  ])
) AS source
ON target.household_id = source.household_id AND target.category_id = source.category_id
WHEN NOT MATCHED THEN
  INSERT (household_id, category_id, category_name, parent_category, category_group, match_pattern, priority, is_active, updated_at)
  VALUES (source.household_id, source.category_id, source.category_name, source.parent_category, source.category_group, source.match_pattern, source.priority, source.is_active, source.updated_at);

