#!/usr/bin/env bash
# SAMWISE_DATA_DIR and SAMWISE_PORT are resolved by the application.
# Start in the foreground. Ctrl+C in this terminal shuts down this instance.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
"${PYTHON_BIN:-python3}" -I -B "$here/packaging/deploy.py" check-run >/dev/null
cd -- "$here"
exec "$here/venv/bin/python" -E -s -B -m samwise_companion
