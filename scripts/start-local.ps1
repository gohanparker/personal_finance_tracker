param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot '.venv-local\Scripts\python.exe'
$dataDir = Join-Path $repoRoot 'local_data'
$processFile = Join-Path $dataDir 'local-processes.json'
$dashboardPort = 8501
$apiHost = if ($env:FINANCE_API_HOST) { $env:FINANCE_API_HOST } else { '0.0.0.0' }
$apiPort = if ($env:FINANCE_API_PORT) { $env:FINANCE_API_PORT } else { '8502' }

if (-not (Test-Path -LiteralPath $venvPython)) {
  throw 'Local environment not found. Run .\scripts\setup-local.ps1 first.'
}
if ($apiPort -notmatch '^\d+$') {
  throw "FINANCE_API_PORT must be a numeric port (got '$apiPort')."
}

function Assert-PortFree {
  param(
    [Parameter(Mandatory = $true)][int]$Port,
    [Parameter(Mandatory = $true)][string]$Purpose
  )

  $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
  if ($listeners.Count -eq 0) { return }

  $owners = @($listeners | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object {
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId = $_" -ErrorAction SilentlyContinue
    if ($owner) { "$($owner.Name) (PID $($owner.ProcessId))" } else { "PID $_" }
  })
  $ownerText = if ($owners.Count -gt 0) { " by $($owners -join ', ')" } else { '' }
  throw "$Purpose port $Port is already in use$ownerText. Stop the process using it (run .\scripts\stop-local.ps1 to stop this project's stack) and try again."
}

$stackPatterns = @(
  '-m\s+scripts\.local_ingestion\b',
  '-m\s+streamlit\s+run\s+scripts[/\\]local_dashboard\.py\b',
  '-m\s+scripts\.mobile_api\b'
)
$running = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
  if ($_.Name -notlike 'python*' -or -not $_.CommandLine) { return $false }
  $cmd = [string]$_.CommandLine
  foreach ($pattern in $stackPatterns) {
    if ([regex]::IsMatch($cmd, $pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)) { return $true }
  }
  return $false
})
if ($running.Count -gt 0) {
  $pids = ($running | ForEach-Object { $_.ProcessId } | Sort-Object -Unique) -join ', '
  throw "A finance stack is already running (PIDs $pids). Run .\scripts\stop-local.ps1 first, or keep using it. Dashboard: http://127.0.0.1:$dashboardPort, API: http://127.0.0.1:$apiPort"
}

Assert-PortFree -Port $dashboardPort -Purpose 'Dashboard'
Assert-PortFree -Port ([int]$apiPort) -Purpose 'Phone API'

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
  -ArgumentList @('-m', 'streamlit', 'run', 'scripts/local_dashboard.py', '--server.headless=true', '--server.address=127.0.0.1', '--server.port', "$dashboardPort") `
  -WorkingDirectory $repoRoot `
  -WindowStyle Hidden `
  -PassThru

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
  dashboard_port = $dashboardPort
  api_host = $apiHost
  api_port = $apiPort
  started_at = (Get-Date).ToString('o')
} | ConvertTo-Json | Set-Content -LiteralPath $processFile -Encoding utf8

$ready = $false
$exitedName = $null
for ($attempt = 0; $attempt -lt 30; $attempt++) {
  Start-Sleep -Milliseconds 500
  if ($watcher.HasExited) { $exitedName = 'Watcher'; break }
  if ($dashboard.HasExited) { $exitedName = 'Dashboard'; break }
  if ($api.HasExited) { $exitedName = 'Phone API'; break }
  try {
    $health = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$dashboardPort/_stcore/health" -TimeoutSec 2 -ErrorAction Stop
    $ping = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$apiPort/api/ping" -TimeoutSec 2 -ErrorAction Stop
    if ($health.StatusCode -eq 200 -and $ping.StatusCode -eq 200 -and $ping.Content -match '"service"\s*:\s*"personal-finance-tracker"') {
      $ready = $true
      break
    }
  } catch {
    # Services are still starting; keep waiting.
  }
}

if (-not $ready) {
  foreach ($started in @($watcher, $dashboard, $api)) {
    if ($started -and -not $started.HasExited) {
      & taskkill.exe /PID $started.Id /T /F 2>$null | Out-Null
    }
  }
  if (Test-Path -LiteralPath $processFile) {
    Remove-Item -LiteralPath $processFile -Force
  }
  if ($exitedName) {
    throw "$exitedName exited during startup. The partial stack was stopped; check for port conflicts or errors and try again."
  }
  throw "The local stack did not become ready (dashboard http://127.0.0.1:$dashboardPort, API http://127.0.0.1:$apiPort). The partial stack was stopped; check for port conflicts and try again."
}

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

if (-not $NoBrowser) {
  Start-Process "http://127.0.0.1:$dashboardPort"
}

Write-Host "Watcher started (PID $($watcher.Id))."
Write-Host "Dashboard started (PID $($dashboard.Id)): http://127.0.0.1:$dashboardPort"
Write-Host "Phone API started (PID $($api.Id)): http://127.0.0.1:$apiPort (listening on $apiHost)"
if ($phoneAddresses.Count -gt 0) {
  $urls = ($phoneAddresses | ForEach-Object { "http://${_}:$apiPort" }) -join ', '
  Write-Host "Phone server address(es): $urls"
}
Write-Host "Account: create a username and PIN on first launch in the dashboard or the Android app (stored in $(Join-Path $dataDir 'account.json'))."
Write-Host 'On your phone, join the same Wi-Fi and open the Android app: it finds this desktop automatically. For Tailscale or other networks, enter the server address in the app Settings. See MOBILE_APP.md.'
Write-Host 'Stop all three with: .\scripts\stop-local.ps1'
