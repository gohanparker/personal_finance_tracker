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

$apiHost = if ($env:FINANCE_API_HOST) { $env:FINANCE_API_HOST } else { '0.0.0.0' }
$apiPort = if ($env:FINANCE_API_PORT) { $env:FINANCE_API_PORT } else { '8502' }
$api = Start-Process `
  -FilePath $venvPython `
  -ArgumentList @('-m', 'scripts.mobile_api', '--data-dir', "`"$dataDir`"", '--host', $apiHost, '--port', $apiPort) `
  -WorkingDirectory $repoRoot `
  -WindowStyle Hidden `
  -PassThru

@{
  watcher_pid = $watcher.Id
  dashboard_pid = $dashboard.Id
  api_pid = $api.Id
  api_host = $apiHost
  api_port = $apiPort
  started_at = (Get-Date).ToString('o')
} | ConvertTo-Json | Set-Content -LiteralPath $processFile -Encoding utf8

$phoneAddresses = @()
try {
  $phoneAddresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
    Where-Object {
      $_.IPAddress -notlike '127.*' -and
      $_.IPAddress -notlike '169.254.*' -and
      $_.PrefixOrigin -ne 'WellKnown'
    } |
    Select-Object -ExpandProperty IPAddress -Unique)
} catch {
  $phoneAddresses = @()
}

Start-Sleep -Seconds 2
Start-Process 'http://127.0.0.1:8501'

Write-Host "Watcher started (PID $($watcher.Id))."
Write-Host "Dashboard started (PID $($dashboard.Id)): http://127.0.0.1:8501"
Write-Host "Phone API started (PID $($api.Id)): http://127.0.0.1:$apiPort (listening on $apiHost)"
if ($phoneAddresses.Count -gt 0) {
  $urls = ($phoneAddresses | ForEach-Object { "http://${_}:$apiPort" }) -join ', '
  Write-Host "Phone server address(es): $urls"
}
Write-Host "App PIN is printed in the API log or stored in $(Join-Path $dataDir 'mobile_access.json') (unless FINANCE_APP_PIN is set)."
Write-Host 'On your phone, connect over Tailscale (recommended) or home Wi-Fi. See MOBILE_APP.md.'
Write-Host 'Stop all three with: .\scripts\stop-local.ps1'
