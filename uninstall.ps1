# Preserves data unless the user requests AND confirms a validated purge.
$ErrorActionPreference = 'Stop'
$python = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } else { 'python' }
& $python -I -B (Join-Path $PSScriptRoot 'packaging\deploy.py') uninstall @args
exit $LASTEXITCODE
