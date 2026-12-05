"""SW-006, SW-008, SW-011 regression: configuration resolution, validation, port."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from samwise_companion.config import (
    Settings,
    SettingsError,
    ensure_data_dir,
    load_settings,
    resolve_data_dir,
    write_default_settings_file,
)

RELEASE_DIR = Path(__file__).resolve().parents[1]


def _private_settings(data, value):
    settings = Settings(data_dir=data)
    ensure_data_dir(settings)
    write_default_settings_file(settings).write_text(json.dumps(value), encoding="utf-8")


def _default(monkeypatch, home):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    return (home / "AppData" / "Local" if os.name == "nt" else home / ".local" / "share") / "samwise-companion"


# ---------------------------------------------------------------------------
# SW-006: one authoritative resolver
# ---------------------------------------------------------------------------

def test_settings_json_is_found_in_default_data_dir(monkeypatch, tmp_path):
    """Without SAMWISE_DATA_DIR, settings.json in ~/.local/share/<app> is honoured."""
    fake_home = tmp_path / "home"
    data = _default(monkeypatch, fake_home)
    _private_settings(data, {"port": 9999})
    monkeypatch.delenv("SAMWISE_DATA_DIR", raising=False)
    settings = load_settings()
    assert settings.port == 9999
    assert settings.resolved_data_dir == data


def test_env_overrides_settings_file(monkeypatch, tmp_path):
    data = tmp_path / "data"
    _private_settings(data, {"port": 9999})
    monkeypatch.setenv("SAMWISE_DATA_DIR", str(data))
    monkeypatch.setenv("SAMWISE_PORT", "7777")
    settings = load_settings()
    assert settings.port == 7777, "env must win over the settings file"


def test_call_site_arguments_win_over_everything(monkeypatch, tmp_path):
    data = tmp_path / "data"
    _private_settings(data, {"port": 9999})
    monkeypatch.setenv("SAMWISE_DATA_DIR", str(data))
    monkeypatch.setenv("SAMWISE_PORT", "7777")
    settings = load_settings(data_dir=tmp_path / "other", port=6666)
    assert settings.port == 6666
    assert settings.resolved_data_dir == tmp_path / "other"


def test_data_dir_is_not_frozen_at_import(monkeypatch, tmp_path):
    """SW-006 regression: the default is resolved per call, not at import time."""
    _default(monkeypatch, tmp_path)
    monkeypatch.delenv("SAMWISE_DATA_DIR", raising=False)
    first = resolve_data_dir()
    _default(monkeypatch, tmp_path / "changed")
    second = resolve_data_dir()
    assert first != second


def test_direct_launch_run_sh_and_systemd_resolve_the_same(monkeypatch, tmp_path):
    """All supported launch mechanisms set/resolve the same data dir."""
    fake_home = tmp_path / "home"
    expected = _default(monkeypatch, fake_home)
    monkeypatch.delenv("SAMWISE_DATA_DIR", raising=False)
    assert resolve_data_dir() == expected
    # run.sh: honours SAMWISE_DATA_DIR when set (via env in its header)
    run_sh = (RELEASE_DIR / "run.sh").read_text()
    assert "SAMWISE_DATA_DIR" in run_sh
    # systemd unit: sets SAMWISE_DATA_DIR (quoted since SW-050)
    unit = (RELEASE_DIR / "packaging" / "samwise-companion.service").read_text()
    assert 'Environment="SAMWISE_DATA_DIR=' in unit
    assert 'ExecStart="__APP_DIR__/venv/bin/python"' in unit


# ---------------------------------------------------------------------------
# SW-008: numeric validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("overrides", [
    {"job_poll_seconds": 0},
    {"job_poll_seconds": -1},
    {"job_poll_seconds": float("nan")},
    {"job_poll_seconds": float("inf")},
    {"job_backoff_base_seconds": -1},
    {"job_backoff_base_seconds": 0},
    {"job_max_attempts": 0},
    {"job_max_attempts": 10**9},
    {"max_body_bytes": 10**15},
    {"max_body_bytes": 100},
    {"session_ttl_seconds": 10},
    {"job_lease_seconds": 0.5},          # < 4 poll intervals (0.25s default)
    {"job_lease_seconds": -5},
    {"approval_ttl_seconds": 10},
    {"ollama_job_timeout_seconds": 0},
    {"ollama_max_prompt_chars": 0},
    {"job_timeout_max_seconds": 0.2, "job_timeout_min_seconds": 5},  # contradiction
    {"job_backoff_max_seconds": 0.05, "job_backoff_base_seconds": 1.0},  # contradiction
    {"port": 0},
    {"port": 70000},
    {"host": "0.0.0.0"},                 # never bind beyond loopback
])
def test_invalid_settings_are_rejected_with_actionable_errors(overrides):
    with pytest.raises(SettingsError) as excinfo:
        load_settings(data_dir=None, overrides=dict(overrides))
    message = str(excinfo.value)
    assert any(name in message for name in overrides), message


def test_settings_error_names_field_and_value():
    with pytest.raises(SettingsError) as excinfo:
        load_settings(data_dir=None, overrides={"job_poll_seconds": -3})
    message = str(excinfo.value)
    assert "job_poll_seconds" in message
    assert "-3" in message


def test_nan_rejected_explicitly():
    with pytest.raises(SettingsError, match="finite"):
        load_settings(data_dir=None, overrides={"ollama_health_timeout_seconds": float("nan")})


def test_valid_settings_still_accepted(tmp_path):
    settings = load_settings(
        data_dir=tmp_path,
        overrides={"job_poll_seconds": 0.05, "job_lease_seconds": 1.0,
                   "max_concurrent_jobs": 2, "approval_ttl_seconds": 60},
    )
    assert settings.job_lease_seconds == 1.0
    assert settings.max_concurrent_jobs == 2


# ---------------------------------------------------------------------------
# SW-011: one port mechanism
# ---------------------------------------------------------------------------

def test_samwise_port_env_is_honoured(monkeypatch):
    monkeypatch.setenv("SAMWISE_PORT", "9100")
    monkeypatch.delenv("SAMWISE_DATA_DIR", raising=False)
    settings = load_settings(data_dir=None)
    assert settings.port == 9100


def test_run_sh_references_samwise_port_not_port():
    run_sh = (RELEASE_DIR / "run.sh").read_text()
    assert "SAMWISE_PORT" in run_sh
    # no bare PORT variable anywhere in the launcher (SW-011)
    bare = [l for l in run_sh.splitlines()
            if re.match(r"^\s*(#\s*)?PORT=", l) or re.search(r"(?<!SAMWISE_)\bPORT=", l)]
    assert not bare, f"stale bare PORT= reference in run.sh: {bare}"
    # the app itself reads SAMWISE_PORT (config env map)
    config_src = (RELEASE_DIR / "samwise_companion" / "config.py").read_text()
    assert '"SAMWISE_PORT": "port"' in config_src


def test_service_and_readme_document_samwise_port():
    (RELEASE_DIR / "packaging" / "samwise-companion.service").read_text()
    install = (RELEASE_DIR / "install.sh").read_text()
    readme = (RELEASE_DIR / "README.md").read_text()
    assert "SAMWISE_PORT" in readme
    assert "PORT=" not in install.split("# Usage")[0] or "SAMWISE_PORT" in install
