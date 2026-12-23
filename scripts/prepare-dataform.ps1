param(
  [Parameter(Mandatory = $true)]
  [ValidateNotNullOrEmpty()]
  [string]$Destination,

  [Parameter(Mandatory = $true)]
  [ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')]
  [string]$ProjectId
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$resolvedDestination = [System.IO.Path]::GetFullPath($Destination)
$definitions = Join-Path $resolvedDestination 'definitions'

New-Item -ItemType Directory -Force -Path $definitions | Out-Null

$settings = Get-Content -Raw -LiteralPath (Join-Path $repoRoot 'workflow_settings.yaml')
$settings = $settings.Replace('CHANGE_ME_GCP_PROJECT', $ProjectId)
Set-Content -LiteralPath (Join-Path $resolvedDestination 'workflow_settings.yaml') -Value $settings -Encoding utf8

Copy-Item -LiteralPath (Join-Path $repoRoot 'sql\dataform_sources.js') -Destination (Join-Path $definitions 'sources.js') -Force

Get-ChildItem -LiteralPath (Join-Path $repoRoot 'sql') -Filter 'dataform_*.sqlx' | ForEach-Object {
  $targetName = $_.Name.Substring('dataform_'.Length)
  Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $definitions $targetName) -Force
}

Write-Host "Prepared Dataform project at $resolvedDestination"

