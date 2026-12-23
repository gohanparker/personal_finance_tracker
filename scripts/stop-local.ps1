$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$processFile = Join-Path $repoRoot 'local_data\local-processes.json'

if (-not (Test-Path -LiteralPath $processFile)) {
  Write-Host 'No locally managed finance processes were recorded.'
  exit 0
}

$managed = Get-Content -Raw -LiteralPath $processFile | ConvertFrom-Json
foreach ($processId in @($managed.watcher_pid, $managed.dashboard_pid)) {
  $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
  if ($process -and $process.ProcessName -like 'python*') {
    Stop-Process -Id $processId
    Write-Host "Stopped PID $processId."
  }
}

Remove-Item -LiteralPath $processFile -Force

