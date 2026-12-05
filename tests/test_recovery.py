"""Restart recovery and durable storage tests.

A killed process leaves jobs in `running`; recovery must requeue (retry
budget remaining) or fail (budget exhausted) — and never lose queued work.
Persistence across process restarts is verified against the same data dir.
"""

from __future__ import annotations

from starlette.testclient import TestClient

from samwise_companion.web.app import create_app

from tests.conftest import BASE, get_csrf, make_settings, post_json, seed_raw_job, wait_job


def _client_for(app):
    return TestClient(app, base_url=BASE, client=("127.0.0.1", 50000))


def test_stuck_running_job_is_requeued_and_completes(tmp_path):
    settings = make_settings(tmp_path)
    db_path = settings.db_path
    # simulate a crash: a delay job left running by a previous process
    job_id = seed_raw_job(db_path, state="running", attempts=1, kind="delay",
                          payload={"seconds": 0.3})
    app = create_app(settings)
    with _client_for(app) as client:
        job = wait_job(client, job_id)
        assert job["state"] == "completed"
        events = client.get(f"/api/jobs/{job_id}").json()["job"]["events"]
        assert any(e["event"] == "requeued-after-restart" for e in events)


def test_stuck_running_job_with_exhausted_budget_fails(tmp_path):
    settings = make_settings(tmp_path)
    job_id = seed_raw_job(settings.db_path, state="running", attempts=3)
    app = create_app(settings)
    with _client_for(app) as client:
        job = wait_job(client, job_id, states=("failed",))
        assert job["state"] == "failed"
        assert job["error"]["type"] == "RestartInterrupted"
        assert "budget exhausted" in job["error"]["message"]
        # failed by recovery, not executed again
        assert job["started_at"] == "2026-01-01T00:00:00.000+00:00"


def test_messages_survive_restart(tmp_path):
    settings = make_settings(tmp_path)
    app1 = create_app(settings)
    with _client_for(app1) as client:
        token = get_csrf(client)
        r = post_json(client, "/api/messages", {"content": "survive restarts"},
                      token=token)
        assert r.status_code == 200
        counter_before = client.get("/api/health").json()["messages_total"]
    app1.state.companion.db.close()

    app2 = create_app(settings)  # fresh process, same data dir
    with _client_for(app2) as client:
        items = client.get("/api/messages").json()["items"]
        assert any(m["content"] == "survive restarts" for m in items)
        assert client.get("/api/health").json()["messages_total"] == counter_before


def test_queued_jobs_resume_after_restart(tmp_path):
    settings = make_settings(tmp_path)
    job_id = seed_raw_job(settings.db_path, state="queued", attempts=0, kind="echo",
                          payload={"message": "queued before crash"})
    app = create_app(settings)
    with _client_for(app) as client:
        job = wait_job(client, job_id)
        assert job["state"] == "completed"
        assert job["result"]["output"] == "queued before crash"


def test_pending_approval_jobs_persist_across_restart(tmp_path):
    settings = make_settings(tmp_path)
    app1 = create_app(settings)
    with _client_for(app1) as client:
        get_csrf(client)
        engine = app1.state.companion.engine
        row, _ = engine.submit("echo", {"message": "needs human"}, force_approval=True)
        job_id = row["id"]
    app1.state.companion.db.close()

    app2 = create_app(settings)
    with _client_for(app2) as client:
        state = client.get(f"/api/jobs/{job_id}").json()["job"]["state"]
        assert state == "pending-approval", "approval state must survive restarts"


def test_database_file_permissions_restrictive(tmp_path):
    import os
    import stat as stat_mod

    settings = make_settings(tmp_path)
    app = create_app(settings)
    with _client_for(app):
        pass
    if os.name == "nt":
        from samwise_companion._windows_private import check_private
        check_private(settings.data_dir)
        check_private(settings.db_path)
        return
    db_stat = os.stat(settings.db_path)
    assert stat_mod.S_IMODE(db_stat.st_mode) == 0o600
    dir_stat = os.stat(settings.data_dir)
    assert stat_mod.S_IMODE(dir_stat.st_mode) == 0o700


def test_wal_mode_active(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    mode = app.state.companion.db.scalar("PRAGMA journal_mode")
    assert str(mode).lower() == "wal"


def test_schema_version_recorded(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    assert app.state.companion.db.get_meta("schema_version") == "2"


def test_v1_database_is_migrated_in_place(tmp_path):
    """A v0.1.0 (schema 1) database opens cleanly in v0.1.1 and gains the
    lease/fingerprint columns and the approval_requests table (SW-003/004)."""
    import sqlite3 as _sqlite3

    from samwise_companion.db import SCHEMA

    settings = make_settings(tmp_path)
    from samwise_companion.config import ensure_data_dir
    ensure_data_dir(settings)
    conn = _sqlite3.connect(str(settings.db_path))
    conn.executescript(SCHEMA)  # v1 layout (no lease columns; SCHEMA is now v2,
    conn.commit()               # so emulate v1 by dropping the added columns)
    conn.execute("DROP TABLE IF EXISTS approval_requests")
    conn.execute("DROP INDEX IF EXISTS idx_jobs_owner")
    conn.execute("ALTER TABLE jobs DROP COLUMN payload_fingerprint")
    conn.execute("ALTER TABLE jobs DROP COLUMN owner")
    conn.execute("ALTER TABLE jobs DROP COLUMN lease_expires_at")
    conn.execute("INSERT INTO meta(key, value) VALUES('schema_version','1')")
    conn.commit()
    conn.close()

    app = create_app(settings)
    db = app.state.companion.db
    assert db.get_meta("schema_version") == "2"
    # legacy columns are now present and usable
    db.execute("UPDATE jobs SET owner = 'x', lease_expires_at = NULL WHERE 1=0")
    row = db.query_one("SELECT * FROM approval_requests LIMIT 1")
    assert row is None  # table exists and is empty
