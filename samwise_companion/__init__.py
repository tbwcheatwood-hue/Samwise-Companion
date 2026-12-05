"""Samwise Companion by Kayock — local capability companion for the Samwise Dot.

Local-first proof-of-concept: a FastAPI application on 127.0.0.1 that pairs
with the Samwise cloud reasoning assistant through the Dot's authorized
Ubuntu browser. See README.md for the verified-evidence statement.
"""

from samwise_companion.version import APP_NAME, APP_VENDOR, SCHEMA_VERSION, __version__

__all__ = ["APP_NAME", "APP_VENDOR", "SCHEMA_VERSION", "__version__"]
