param(
  [Parameter(Mandatory = $true)]
  [ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')]
  [string]$ProjectId,

  [Parameter(Mandatory = $true)]
  [ValidateNotNullOrEmpty()]
  [string]$DriveInboxFolderId,

  [Parameter(Mandatory = $true)]
  [ValidateNotNullOrEmpty()]
  [string]$DriveProcessedFolderId,

  [Parameter(Mandatory = $true)]
  [ValidateNotNullOrEmpty()]
  [string]$DriveReviewFolderId,

  [string]$Location = 'australia-southeast1',

  [ValidatePattern('^[a-z0-9_-]{1,64}$')]
  [string]$HouseholdId = 'home',

  [ValidatePattern('^[a-z0-9_-]{1,64}$')]
  [string]$DefaultAccountId = 'everyday',

  [ValidatePattern('^[A-Z]{3}$')]
  [string]$DefaultCurrency = 'AUD',

  [string]$Schedule = '*/5 * * * *',

  [string]$TimeZone = 'Australia/Sydney'
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$serviceName = 'finance-drive-ingestor'
$schedulerJob = 'finance-drive-ingestion'
$ingestorAccountId = 'finance-ingestor'
$schedulerAccountId = 'finance-scheduler'
$ingestorSa = "$ingestorAccountId@$ProjectId.iam.gserviceaccount.com"
$schedulerSa = "$schedulerAccountId@$ProjectId.iam.gserviceaccount.com"

if (-not (Get-Command gcloud -ErrorAction SilentlyContinue)) {
  throw 'gcloud was not found. Install the Google Cloud CLI first.'
}

Write-Host "Bootstrapping BigQuery and required APIs in $ProjectId..."
& (Join-Path $PSScriptRoot 'deploy.ps1') `
  -ProjectId $ProjectId `
  -Location $Location `
  -HouseholdId $HouseholdId
if ($LASTEXITCODE -ne 0) { throw 'BigQuery bootstrap failed.' }

Write-Host 'Enabling serverless ingestion APIs...'
& gcloud services enable `
  run.googleapis.com `
  cloudbuild.googleapis.com `
  artifactregistry.googleapis.com `
  cloudscheduler.googleapis.com `
  iamcredentials.googleapis.com `
  --project $ProjectId
if ($LASTEXITCODE -ne 0) { throw 'Failed to enable serverless ingestion APIs.' }

& gcloud iam service-accounts describe $ingestorSa --project $ProjectId *> $null
if ($LASTEXITCODE -ne 0) {
  & gcloud iam service-accounts create $ingestorAccountId `
    --display-name 'Finance Drive ingestion service' `
    --project $ProjectId
  if ($LASTEXITCODE -ne 0) { throw 'Failed to create the ingestion service account.' }
}

& gcloud iam service-accounts describe $schedulerSa --project $ProjectId *> $null
if ($LASTEXITCODE -ne 0) {
  & gcloud iam service-accounts create $schedulerAccountId `
    --display-name 'Finance ingestion scheduler' `
    --project $ProjectId
  if ($LASTEXITCODE -ne 0) { throw 'Failed to create the scheduler service account.' }
}

Write-Host 'Granting BigQuery Job User and dataset-scoped raw-data access...'
& gcloud projects add-iam-policy-binding $ProjectId `
  --member "serviceAccount:$ingestorSa" `
  --role 'roles/bigquery.jobUser' `
  --condition None `
  --quiet | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Failed to grant BigQuery Job User to $ingestorSa." }

& bq add-iam-policy-binding `
  --project_id=$ProjectId `
  --dataset `
  --member="serviceAccount:$ingestorSa" `
  --role='roles/bigquery.dataEditor' `
  "$ProjectId`:finance_raw" | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Failed to grant dataset-scoped access to finance_raw.' }

$envVars = @(
  "GCP_PROJECT_ID=$ProjectId",
  "BQ_LOCATION=$Location",
  "HOUSEHOLD_ID=$HouseholdId",
  "DEFAULT_ACCOUNT_ID=$DefaultAccountId",
  "DEFAULT_CURRENCY=$DefaultCurrency",
  "DRIVE_INBOX_FOLDER_ID=$DriveInboxFolderId",
  "DRIVE_PROCESSED_FOLDER_ID=$DriveProcessedFolderId",
  "DRIVE_REVIEW_FOLDER_ID=$DriveReviewFolderId",
  'MAX_FILES_PER_RUN=20',
  'MAX_FILE_SIZE_MB=25'
) -join ','

Write-Host "Deploying private Cloud Run service $serviceName..."
& gcloud run deploy $serviceName `
  --source $repoRoot `
  --region $Location `
  --project $ProjectId `
  --service-account $ingestorSa `
  --no-allow-unauthenticated `
  --cpu 1 `
  --memory 1Gi `
  --min 0 `
  --max 1 `
  --concurrency 1 `
  --timeout 900 `
  "--set-env-vars=$envVars" `
  --quiet
if ($LASTEXITCODE -ne 0) { throw 'Cloud Run deployment failed.' }

$serviceUrl = (& gcloud run services describe $serviceName `
  --region $Location `
  --project $ProjectId `
  --format 'value(status.url)').Trim()
if (-not $serviceUrl) { throw 'Cloud Run service URL was not returned.' }

& gcloud run services add-iam-policy-binding $serviceName `
  --region $Location `
  --project $ProjectId `
  --member "serviceAccount:$schedulerSa" `
  --role 'roles/run.invoker' `
  --quiet | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Failed to authorize the scheduler.' }

& gcloud scheduler jobs describe $schedulerJob --location $Location --project $ProjectId *> $null
if ($LASTEXITCODE -eq 0) {
  & gcloud scheduler jobs update http $schedulerJob `
    --location $Location `
    --project $ProjectId `
    --schedule $Schedule `
    --time-zone $TimeZone `
    --uri "$serviceUrl/run" `
    --http-method POST `
    --oidc-service-account-email $schedulerSa `
    --oidc-token-audience $serviceUrl `
    --attempt-deadline 900s `
    --quiet
} else {
  & gcloud scheduler jobs create http $schedulerJob `
    --location $Location `
    --project $ProjectId `
    --schedule $Schedule `
    --time-zone $TimeZone `
    --uri "$serviceUrl/run" `
    --http-method POST `
    --oidc-service-account-email $schedulerSa `
    --oidc-token-audience $serviceUrl `
    --attempt-deadline 900s `
    --quiet
}
if ($LASTEXITCODE -ne 0) { throw 'Failed to configure Cloud Scheduler.' }

Write-Host ''
Write-Host 'Drive ingestion deployment complete.'
Write-Host "Share the parent Drive folder with this address as Editor: $ingestorSa"
Write-Host "Service: $serviceUrl"
Write-Host "Schedule: $Schedule ($TimeZone)"
