"""Shared fixtures for the Samwise Companion test suite.

The suite exercises the real application end-to-end through TestClient
(lifespan included), so the job engine, middleware, sessions and SQLite
persistence all run exactly as they do under uvicorn — only faster, with
short poll/backoff intervals.
"""

from __future__ import annotations

import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from samwise_companion.config import Settings, ensure_data_dir
from samwise_companion.web.app import create_app

BASE = "http://127.0.0.1:8787"  # must match Settings.port so Host/Origin checks pass

FAST_SETTINGS = {
    "job_poll_seconds": 0.05,
    "job_backoff_base_seconds": 0.05,
    "job_backoff_max_seconds": 0.2,
    "job_timeout_min_seconds": 0.2,
}


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {"data_dir": tmp_path / "data", "port": 8787, **FAST_SETTINGS}
    values.update(overrides)
    return Settings(**values)


def make_app(tmp_path: Path, http_client=None, **overrides):
    return create_app(make_settings(tmp_path, **overrides), http_client=http_client)


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def client(app):
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        yield c


def get_csrf(client) -> str:
    """Establish a session and return its CSRF token (as a browser agent would)."""
    r = client.get("/")
    assert r.status_code == 200, r.text[:400]
    match = re.search(r'name="csrf-token" content="([^"]+)"', r.text)
    assert match, "csrf-token meta tag missing from page"
    return match.group(1)


def post_json(client, url: str, payload: dict, *, token: str | None = None,
              headers: dict | None = None):
    head = {"Content-Type": "application/json"}
    if token:
        head["X-CSRF-Token"] = token
    if headers:
        head.update(headers)
    return client.post(url, content=json_dumps(payload), headers=head)


def json_dumps(payload: dict) -> str:
    import json
    return json.dumps(payload)


def wait_job(client, job_id: str, states=("completed",), timeout: float = 25.0):
    """Poll until the job reaches one of `states`; returns the final job dict."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/jobs/{job_id}")
        assert r.status_code == 200, f"job {job_id} lookup failed: {r.status_code}"
        last = r.json()["job"]
        if last["state"] in states:
            return last
        time.sleep(0.05)
    raise AssertionError(
        f"job {job_id} did not reach {states} within {timeout}s (last state: "
        f"{last['state'] if last else 'unknown'}; error: {last['error'] if last else '?'})"
    )


def seed_raw_job(db_path: Path, *, state: str, attempts: int, kind: str = "delay",
                 payload: dict | None = None) -> str:
    """Insert a job row directly (simulating a crash mid-run for recovery tests).

    The schema is created with the same DDL the app uses, so the raw row lands
    in a database that looks exactly like one a previous process left behind.
    """
    from samwise_companion.db import SCHEMA

    ensure_data_dir(Settings(data_dir=db_path.parent))
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA)
    job_id = "job_" + "f" * 24 + str(attempts)
    conn.execute(
        "INSERT INTO jobs(id, kind, payload, state, priority, attempts, max_attempts, "
        "timeout_seconds, created_at, started_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            job_id, kind, payload_json(payload or {"seconds": 1}), state, 5,
            attempts, 3, 130.0, "2026-01-01T00:00:00.000+00:00",
            "2026-01-01T00:00:00.000+00:00",
        ),
    )
    conn.commit()
    conn.close()
    return job_id


def payload_json(payload: dict) -> str:
    import json
    return json.dumps(payload)


class Concurrent:
    """Helper to run the same callable across threads against one TestClient."""

    @staticmethod
    def run(fn, n: int):
        with ThreadPoolExecutor(max_workers=n) as pool:
            return list(pool.map(lambda _: fn(), range(n)))
