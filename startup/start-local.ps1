param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot '.venv-local\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $venvPython)) {
  throw 'Local environment not found. Run .\scripts\setup-local.ps1 first.'
}

$launchArgs = @((Join-Path $repoRoot 'scripts\start_local.py'))
if ($NoBrowser) {
  $launchArgs += '--no-browser'
}

& $venvPython @launchArgs
exit $LASTEXITCODE
