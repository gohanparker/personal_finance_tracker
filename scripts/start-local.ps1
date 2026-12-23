$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot '.venv-local\Scripts\python.exe'
$dataDir = Join-Path $repoRoot 'local_data'
$processFile = Join-Path $dataDir 'local-processes.json'

if (-not (Test-Path -LiteralPath $venvPython)) {
  throw 'Local environment not found. Run .\scripts\setup-local.ps1 first.'
}

New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$env:FINANCE_DATA_DIR = $dataDir

$watcher = Start-Process `
  -FilePath $venvPython `
  -ArgumentList @('-m', 'scripts.local_ingestion', '--interval', '10') `
  -WorkingDirectory $repoRoot `
  -WindowStyle Hidden `
  -PassThru

$dashboard = Start-Process `
  -FilePath $venvPython `
  -ArgumentList @('-m', 'streamlit', 'run', 'scripts/local_dashboard.py', '--server.headless=true', '--server.address=127.0.0.1') `
  -WorkingDirectory $repoRoot `
  -WindowStyle Hidden `
  -PassThru

@{
  watcher_pid = $watcher.Id
  dashboard_pid = $dashboard.Id
  started_at = (Get-Date).ToString('o')
} | ConvertTo-Json | Set-Content -LiteralPath $processFile -Encoding utf8

Start-Sleep -Seconds 2
Start-Process 'http://127.0.0.1:8501'

Write-Host "Watcher started (PID $($watcher.Id))."
Write-Host "Dashboard started (PID $($dashboard.Id)): http://127.0.0.1:8501"
Write-Host 'Stop both with: .\scripts\stop-local.ps1'

