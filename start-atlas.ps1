# Windows one-command launcher for the Atlas proxy and dashboard.
$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Write-Error "Atlas virtual environment is missing. Run .\install.ps1 first."
    exit 2
}

& $Python (Join-Path $RepoRoot "setup\startup_launcher.py") @args
exit $LASTEXITCODE
