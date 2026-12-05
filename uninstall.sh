#!/usr/bin/env bash
# Default: remove only the release's managed venv. See UPGRADING.md for purge.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec "${PYTHON_BIN:-python3}" -I -B "$here/packaging/deploy.py" uninstall "$@"
