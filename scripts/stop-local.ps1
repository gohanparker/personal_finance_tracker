$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$processFile = Join-Path $repoRoot 'local_data\local-processes.json'

$targets = @(
  @{ Name = 'Launcher'; Pattern = 'scripts[\\/]start_local\.py\b' },
  @{ Name = 'Watcher'; Pattern = '-m\s+scripts\.local_ingestion\b' },
  @{ Name = 'Dashboard'; Pattern = '-m\s+streamlit\s+run\s+scripts[/\\]local_dashboard\.py\b' },
  @{ Name = 'Phone API'; Pattern = '-m\s+scripts\.mobile_api\b' }
)

$pythonProcesses = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'python*' })
$stopped = 0

foreach ($target in $targets) {
  $candidates = @($pythonProcesses | Where-Object {
    $_.CommandLine -and [regex]::IsMatch([string]$_.CommandLine, $target.Pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
  } | Sort-Object @{ Expression = { if ([string]$_.CommandLine -like '*.venv-local*') { 0 } else { 1 } } }, ProcessId)

  foreach ($candidate in $candidates) {
    $alive = Get-CimInstance Win32_Process -Filter "ProcessId = $($candidate.ProcessId)" -ErrorAction SilentlyContinue
    # A stopped parent takes its children down too; skip children that are already gone.
    if (-not $alive -or -not $alive.CommandLine -or -not [regex]::IsMatch([string]$alive.CommandLine, $target.Pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)) {
      continue
    }
    # taskkill writes errors to stderr if the process exits mid-scan; do not let that abort cleanup.
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
      & taskkill.exe /PID $candidate.ProcessId /T /F 2>$null | Out-Null
    } finally {
      $ErrorActionPreference = $previousErrorAction
    }
    Write-Host "Stopped $($target.Name) (PID $($candidate.ProcessId))."
    $stopped++
  }
}

if (Test-Path -LiteralPath $processFile) {
  Remove-Item -LiteralPath $processFile -Force
}

if ($stopped -eq 0) {
  Write-Host 'No running finance processes were found.'
}
