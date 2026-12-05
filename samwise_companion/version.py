"""Single source of truth for application identity and versions.

Every surface that reports a version (JSON API, HTML footer, capability
directory, health endpoint) must derive its value from this module so the
"version consistency" qualification test can hold it to account.
"""

APP_NAME = "Samwise Companion"
APP_VENDOR = "Kayock"
APP_ID = "samwise-companion"

#: Human-readable application version (this release).
__version__ = "0.2.0"
RELEASE_TAG = "v0.2.0"

#: Bump when the SQLite schema or capability-directory contract changes.
#: v2 (0.1.1): worker-lease columns + payload fingerprints + approval_requests.
#: Unchanged in v0.1.2-v0.1.4 (correctness and packaging repairs; schema is additive-compatible).
SCHEMA_VERSION = 2

#: Product line this component belongs to.
COMPANION_LINE = "Samwise Companion by Kayock"

RELEASE_TAGLINE = "Local capability companion for the Samwise Dot"


def version_string() -> str:
    """e.g. ``Samwise Companion 0.1.1 (schema 2)``."""
    return f"{APP_NAME} {__version__} (schema {SCHEMA_VERSION})"
