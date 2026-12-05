#!/usr/bin/env bash
# Offline: bash install.sh --wheelhouse /absolute/local/wheels
# Optional unit preview: bash install.sh --print-systemd-unit (stdout only).
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec "${PYTHON_BIN:-python3}" -I -B "$here/packaging/deploy.py" install "$@"
