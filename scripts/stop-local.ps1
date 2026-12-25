$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$processFile = Join-Path $repoRoot 'local_data\local-processes.json'

if (-not (Test-Path -LiteralPath $processFile)) {
  Write-Host 'No locally managed finance processes were recorded.'
  exit 0
}

$managed = Get-Content -Raw -LiteralPath $processFile | ConvertFrom-Json
$targets = @(
  @{ Name = 'Watcher'; Pid = $managed.watcher_pid; Pattern = 'local_ingestion' },
  @{ Name = 'Dashboard'; Pid = $managed.dashboard_pid; Pattern = 'local_dashboard' },
  @{ Name = 'Phone API'; Pid = $managed.api_pid; Pattern = 'mobile_api' }
)

foreach ($target in $targets) {
  $processId = $target.Pid
  if (-not $processId) { continue }

  $process = $null
  try {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction Stop
  } catch {
    $process = $null
  }

  if (-not $process) {
    Write-Host "Skipped $($target.Name) (PID $processId): process not found."
    continue
  }

  $commandLine = [string]$process.CommandLine
  if ($commandLine -and $commandLine.IndexOf($target.Pattern, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
    Stop-Process -Id $processId -ErrorAction SilentlyContinue
    Write-Host "Stopped $($target.Name) (PID $processId)."
  } else {
    Write-Host "Skipped $($target.Name) (PID $processId): PID no longer matches the finance $($target.Name.ToLower())."
  }
}

Remove-Item -LiteralPath $processFile -Force
