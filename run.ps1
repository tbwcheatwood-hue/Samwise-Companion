# Synchronous, foreground only. Ctrl+C in THIS console requests graceful shutdown.
$ErrorActionPreference = 'Stop'
$python = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } else { 'python' }
& $python -I -B (Join-Path $PSScriptRoot 'packaging\deploy.py') check-run | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location -LiteralPath $PSScriptRoot
try {
    & (Join-Path $PSScriptRoot 'venv\Scripts\python.exe') -E -s -B -m samwise_companion
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result
