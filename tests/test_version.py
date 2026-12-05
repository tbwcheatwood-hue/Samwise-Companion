"""Version consistency: every surface must report the same version."""

from __future__ import annotations

import samwise_companion
from samwise_companion.version import SCHEMA_VERSION, __version__, version_string


def test_package_version():
    assert samwise_companion.__version__ == __version__ == "0.2.0"
    assert samwise_companion.APP_NAME == "Samwise Companion"
    assert samwise_companion.APP_VENDOR == "Kayock"


def test_api_version_matches(client):
    body = client.get("/api/version").json()
    assert body["version"] == __version__


def test_health_version_matches(client):
    body = client.get("/api/health").json()
    assert body["version"] == __version__
    assert body["schema_version"] == SCHEMA_VERSION


def test_html_footer_version_matches(client):
    r = client.get("/")
    assert f"v{__version__}" in r.text
    assert version_string().split()[0] in r.text


def test_capabilities_schema_version_matches(client):
    directory = client.get("/api/capabilities").json()["directory"]
    assert directory["schema_version"] == SCHEMA_VERSION
    assert directory["app"]["version"] == __version__


def test_version_string_format():
    assert version_string() == f"Samwise Companion {__version__} (schema {SCHEMA_VERSION})"
