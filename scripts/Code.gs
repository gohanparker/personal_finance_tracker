const REQUIRED_HEADERS = [
  'transaction_date',
  'account_id',
  'transaction_type',
  'amount',
  'currency',
  'transaction_id',
  'synced_at',
  'sync_error'
];

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('Finance Tracker')
    .addItem('Set up Transactions tab', 'setupTransactionSheet')
    .addItem('Sync unsynced rows', 'syncTransactions')
    .addToUi();
}

function setupTransactionSheet() {
  const spreadsheet = SpreadsheetApp.getActive();
  const sheet = spreadsheet.getSheetByName('Transactions') || spreadsheet.insertSheet('Transactions');
  const headers = [
    'transaction_date', 'account_id', 'description', 'counterparty',
    'category_input', 'transaction_type', 'amount', 'currency',
    'status', 'notes', 'source_record_id', 'transaction_id',
    'synced_at', 'sync_error'
  ];

  if (sheet.getLastRow() === 0) {
    sheet.getRange(1, 1, 1, headers.length).setValues([headers]);
  }

  const headerMap = getHeaderMap_(sheet);
  validateHeaders_(headerMap);
  sheet.setFrozenRows(1);
  sheet.getRange(2, headerMap.transaction_type + 1, Math.max(sheet.getMaxRows() - 1, 1), 1)
    .setDataValidation(SpreadsheetApp.newDataValidation().requireValueInList(['income', 'expense', 'transfer'], true).build());
  sheet.getRange(2, headerMap.status + 1, Math.max(sheet.getMaxRows() - 1, 1), 1)
    .setDataValidation(SpreadsheetApp.newDataValidation().requireValueInList(['posted', 'pending'], true).build());
  sheet.getRange(2, headerMap.currency + 1, Math.max(sheet.getMaxRows() - 1, 1), 1)
    .setDataValidation(SpreadsheetApp.newDataValidation().requireValueInList(['AUD', 'NZD', 'USD', 'EUR', 'GBP'], true).build());
  sheet.autoResizeColumns(1, headers.length);
}

function syncTransactions() {
  const config = getConfig_();
  const sheet = SpreadsheetApp.getActive().getSheetByName('Transactions');
  if (!sheet) throw new Error('Transactions tab not found. Use Finance Tracker → Set up Transactions tab.');

  const headerMap = getHeaderMap_(sheet);
  validateHeaders_(headerMap);
  if (sheet.getLastRow() < 2) return;

  const data = sheet.getRange(2, 1, sheet.getLastRow() - 1, sheet.getLastColumn()).getValues();
  const pending = [];

  data.forEach((row, index) => {
    const rowNumber = index + 2;
    if (isBlank_(row[headerMap.transaction_date]) || !isBlank_(row[headerMap.synced_at])) return;

    let transactionId = String(row[headerMap.transaction_id] || '').trim();
    if (!transactionId) {
      transactionId = Utilities.getUuid();
      sheet.getRange(rowNumber, headerMap.transaction_id + 1).setValue(transactionId);
    }

    try {
      const record = buildRecord_(row, headerMap, config.householdId, transactionId);
      pending.push({ rowNumber, transactionId, record });
      sheet.getRange(rowNumber, headerMap.sync_error + 1).clearContent();
    } catch (error) {
      sheet.getRange(rowNumber, headerMap.sync_error + 1).setValue(error.message);
    }
  });

  const batchSize = 400;
  for (let start = 0; start < pending.length; start += batchSize) {
    const batch = pending.slice(start, start + batchSize);
    const body = batch.map(item => JSON.stringify(item.record)).join('\n');
    let errorMessage = '';
    try {
      const job = BigQuery.Jobs.insert(
        {
          configuration: {
            load: {
              destinationTable: {
                projectId: config.projectId,
                datasetId: config.datasetId,
                tableId: config.tableId
              },
              sourceFormat: 'NEWLINE_DELIMITED_JSON',
              writeDisposition: 'WRITE_APPEND',
              createDisposition: 'CREATE_NEVER',
              maxBadRecords: 0
            }
          }
        },
        config.projectId,
        Utilities.newBlob(body, 'application/x-ndjson')
      );
      const completed = waitForJob_(config.projectId, job.jobReference.jobId, job.jobReference.location);
      if (completed.status && completed.status.errorResult) {
        errorMessage = completed.status.errorResult.message || 'BigQuery batch load failed';
      }
    } catch (error) {
      errorMessage = error.message;
    }

    batch.forEach(item => {
      if (errorMessage) {
        sheet.getRange(item.rowNumber, headerMap.sync_error + 1).setValue(errorMessage);
      } else {
        sheet.getRange(item.rowNumber, headerMap.synced_at + 1).setValue(new Date());
        sheet.getRange(item.rowNumber, headerMap.sync_error + 1).clearContent();
      }
    });
  }

  SpreadsheetApp.flush();
  SpreadsheetApp.getUi().alert(`Sync complete: ${pending.length} row(s) attempted.`);
}

function waitForJob_(projectId, jobId, location) {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    const job = BigQuery.Jobs.get(projectId, jobId, { location });
    if (job.status && job.status.state === 'DONE') return job;
    Utilities.sleep(2000);
  }
  throw new Error(`BigQuery load job ${jobId} did not finish within two minutes`);
}

function buildRecord_(row, h, householdId, transactionId) {
  const transactionType = String(row[h.transaction_type] || '').trim().toLowerCase();
  if (!['income', 'expense', 'transfer'].includes(transactionType)) {
    throw new Error('transaction_type must be income, expense, or transfer');
  }

  const amount = Number(row[h.amount]);
  if (!Number.isFinite(amount) || amount <= 0) throw new Error('amount must be a positive number');

  const currency = String(row[h.currency] || '').trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) throw new Error('currency must be a three-letter ISO code');

  const accountId = String(row[h.account_id] || '').trim().toLowerCase();
  if (!accountId) throw new Error('account_id is required');

  return {
    transaction_id: transactionId,
    household_id: householdId,
    account_id: accountId,
    transaction_date: toDateString_(row[h.transaction_date]),
    description: optionalString_(row, h.description),
    counterparty: optionalString_(row, h.counterparty),
    category_input: optionalString_(row, h.category_input),
    transaction_type: transactionType,
    amount,
    currency,
    status: optionalString_(row, h.status) || 'posted',
    source_system: 'google_sheets',
    source_record_id: optionalString_(row, h.source_record_id),
    notes: optionalString_(row, h.notes),
    loaded_at: new Date().toISOString()
  };
}

function getConfig_() {
  const properties = PropertiesService.getScriptProperties();
  const config = {
    projectId: properties.getProperty('GCP_PROJECT_ID'),
    datasetId: properties.getProperty('BQ_DATASET_ID') || 'finance_raw',
    tableId: properties.getProperty('BQ_TABLE_ID') || 'transactions',
    householdId: (properties.getProperty('HOUSEHOLD_ID') || '').trim().toLowerCase()
  };
  if (!config.projectId) throw new Error('Missing script property GCP_PROJECT_ID');
  if (!config.householdId) throw new Error('Missing script property HOUSEHOLD_ID');
  return config;
}

function getHeaderMap_(sheet) {
  const headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getDisplayValues()[0];
  return headers.reduce((map, header, index) => {
    const key = String(header).trim().toLowerCase();
    if (key) map[key] = index;
    return map;
  }, {});
}

function validateHeaders_(headerMap) {
  const missing = REQUIRED_HEADERS.filter(header => headerMap[header] === undefined);
  if (missing.length) throw new Error(`Missing required headers: ${missing.join(', ')}`);
}

function toDateString_(value) {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) throw new Error('transaction_date is invalid');
  return Utilities.formatDate(date, Session.getScriptTimeZone(), 'yyyy-MM-dd');
}

function optionalString_(row, index) {
  if (index === undefined) return null;
  const value = String(row[index] || '').trim();
  return value || null;
}

function isBlank_(value) {
  return value === '' || value === null || value === undefined;
}
