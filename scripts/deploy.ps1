param(
  [Parameter(Mandatory = $true)]
  [ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')]
  [string]$ProjectId,

  [ValidateNotNullOrEmpty()]
  [string]$Location = 'australia-southeast1',

  [ValidatePattern('^[a-z0-9_-]{1,64}$')]
  [string]$HouseholdId = 'home'
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$bootstrapPath = Join-Path $repoRoot 'sql\bootstrap.sql'
$seedPath = Join-Path $repoRoot 'sql\seed_reference.sql'

if (-not (Get-Command gcloud -ErrorAction SilentlyContinue)) {
  throw 'gcloud was not found. Install the Google Cloud CLI first.'
}

if (-not (Get-Command bq -ErrorAction SilentlyContinue)) {
  throw 'bq was not found. Install the BigQuery component of the Google Cloud CLI first.'
}

Write-Host "Enabling Google Cloud APIs in $ProjectId..."
& gcloud services enable bigquery.googleapis.com dataform.googleapis.com drive.googleapis.com --project $ProjectId
if ($LASTEXITCODE -ne 0) { throw 'Failed to enable required Google Cloud APIs.' }

$sql = Get-Content -Raw -LiteralPath $bootstrapPath
$sql = $sql.Replace('__PROJECT_ID__', $ProjectId).Replace('__LOCATION__', $Location)

Write-Host "Creating BigQuery datasets and raw tables in $Location..."
$sql | & bq query --project_id=$ProjectId --location=$Location --use_legacy_sql=false
if ($LASTEXITCODE -ne 0) { throw 'BigQuery bootstrap failed.' }

$seedSql = Get-Content -Raw -LiteralPath $seedPath
$seedSql = $seedSql.Replace('__PROJECT_ID__', $ProjectId).Replace('__HOUSEHOLD_ID__', $HouseholdId)

Write-Host "Seeding reference categories and the starter account for household $HouseholdId..."
$seedSql | & bq query --project_id=$ProjectId --location=$Location --use_legacy_sql=false
if ($LASTEXITCODE -ne 0) { throw 'Reference seed failed.' }

Write-Host 'Bootstrap complete.'
Write-Host "Next: set defaultProject: $ProjectId in dataform\workflow_settings.yaml and run the Dataform workspace."
