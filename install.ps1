# No elevation, activation, policy change, scheduled task or background service.
# Example: .\install.ps1 --wheelhouse 'C:\offline wheels'
$ErrorActionPreference = 'Stop'
$python = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } else { 'python' }
& $python -I -B (Join-Path $PSScriptRoot 'packaging\deploy.py') install @args
exit $LASTEXITCODE
