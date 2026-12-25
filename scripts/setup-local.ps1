param(
  [string]$PythonCommand = 'python'
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPath = Join-Path $repoRoot '.venv-local'
$venvPython = Join-Path $venvPath 'Scripts\python.exe'

if (-not (Get-Command $PythonCommand -ErrorAction SilentlyContinue)) {
  throw "Python was not found. Install Python 3.11 or newer, then rerun this script."
}

if (-not (Test-Path -LiteralPath $venvPython)) {
  Write-Host 'Creating the local Python environment...'
  & $PythonCommand -m venv $venvPath
  if ($LASTEXITCODE -ne 0) { throw 'Failed to create the Python environment.' }
}

Write-Host 'Installing the local database, PDF parser, and dashboard...'
& $venvPython -m pip install --disable-pip-version-check -r (Join-Path $repoRoot 'requirements-local.txt')
if ($LASTEXITCODE -ne 0) { throw 'Failed to install local dependencies.' }

Push-Location $repoRoot
try {
  & $venvPython -m scripts.local_ingestion --once
  if ($LASTEXITCODE -ne 0) { throw 'Failed to initialize the local finance database.' }
} finally {
  Pop-Location
}

Write-Host ''
Write-Host 'Local setup complete.'
Write-Host "Drop CSV and PDF files into: $(Join-Path $repoRoot 'local_data\accounts')"
Write-Host 'Start the watcher and dashboard with: .\scripts\start-local.ps1'

