"""SW-003 regression: worker ownership, lease semantics, multiprocess safety.

Genuine multi-PROCESS tests: real Python subprocesses run engines against one
SQLite database concurrently. No duplicates, no theft of live leases, lease-
expired work is reclaimed exactly once.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from samwise_companion.db import Database

from tests.conftest import make_settings

WORKER = Path(__file__).parent / "_worker_proc.py"


def _spawn(mode: str, db_path: Path, seconds: float, lease: float = 4.0,
           timeout: float = 60.0) -> subprocess.CompletedProcess:
    release_dir = Path(__file__).resolve().parents[1]
    db_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(release_dir))
    return subprocess.run(
        [sys.executable, str(WORKER), mode, str(db_path), str(seconds),
         str(release_dir), str(lease)],
        capture_output=True, text=True, timeout=timeout, env=env,
    )


def _wait_all_done(db_path: Path, total: int, timeout: float = 30.0) -> None:
    conn = sqlite3.connect(str(db_path))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        done = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE state='completed'").fetchone()[0]
        other = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
        if done >= total and other == 0:
            conn.close()
            return
        time.sleep(0.1)
    conn.close()
    raise AssertionError(f"only {done}/{total} jobs finished within {timeout}s")


def _spawn_concurrent(mode: str, db_path: Path, seconds: float, count: int,
                      lease: float = 4.0) -> list[subprocess.Popen]:
    """SW-054: launch `count` worker processes CONCURRENTLY via Popen (the old
    test used blocking subprocess.run, so workers ran one after another and the
    contention claim was false)."""
    release_dir = Path(__file__).resolve().parents[1]
    db_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(release_dir))
    procs = []
    for _ in range(count):
        procs.append(subprocess.Popen(
            [sys.executable, str(WORKER), mode, str(db_path), str(seconds),
             str(release_dir), str(lease)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env))
    return procs


def _wait_procs(procs: list[subprocess.Popen], timeout: float = 90.0):
    results = []
    deadline = time.monotonic() + timeout
    for proc in procs:
        remaining = max(5.0, deadline - time.monotonic())
        out, err = proc.communicate(timeout=remaining)
        results.append((proc.returncode, out, err))
    return results


def test_three_processes_execute_queue_without_duplicates(tmp_path):
    """3 OS processes race CONCURRENTLY on one database: every job executes
    exactly once (SW-054 qualification: this is now genuine contention)."""
    settings = make_settings(tmp_path)
    db_path = settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(db_path)
    from samwise_companion.jobs.engine import JobEngine
    from samwise_companion.jobs.tasks import build_default_registry

    engine = JobEngine(db, _stub_settings(lease=6.0), build_default_registry())
    total = 24
    for i in range(total):
        engine.submit("echo", {"message": f"multiproc-{i}"})

    procs = _spawn_concurrent("run", db_path, 2.5, count=3, lease=6.0)
    _wait_all_done(db_path, total)
    results = _wait_procs(procs)
    for returncode, out, err in results:
        assert returncode == 0, err[-800:]

    rows = db.query_all("SELECT id, attempts, state FROM jobs")
    assert len(rows) == total
    for row in rows:
        assert row["state"] == "completed"
        assert row["attempts"] == 1, f"job {row['id']} executed {row['attempts']} times"
        claimed = db.query_one(
            "SELECT COUNT(*) AS n FROM job_events WHERE job_id=? AND event='claimed'",
            (row["id"],),
        )["n"]
        assert claimed == 1, f"job {row['id']} was claimed {claimed} times"


def _stub_settings(lease: float):
    from tests._worker_proc import WorkerSettings

    s = WorkerSettings()
    s.job_lease_seconds = lease
    return s


def test_live_lease_is_not_reclaimed_by_recovery(tmp_path):
    """A running job with a live (unexpired) lease is left untouched by a
    second process's recovery — the owner may still be executing it."""
    settings = make_settings(tmp_path)
    db_path = settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    proc = _spawn("claim-die", db_path, 2.0, lease=30.0, timeout=30)
    assert proc.returncode == 75, proc.stderr[-500:]  # died after claiming, by design
    conn = sqlite3.connect(str(db_path))
    job_id = conn.execute("SELECT id FROM jobs WHERE state='running'").fetchone()[0]
    conn.close()

    # a fresh engine performs startup recovery against the same database
    from samwise_companion.db import Database
    from samwise_companion.jobs.engine import JobEngine
    from samwise_companion.jobs.tasks import build_default_registry

    db = Database(db_path)
    engine = JobEngine(db, _stub_settings(lease=30.0), build_default_registry())
    summary = engine.recover()
    assert summary["left_running"] == 1, summary
    assert summary["requeued"] == 0
    row = engine.get(job_id)
    assert row["state"] == "running", "live lease must not be reclaimed"


def test_expired_lease_is_reclaimed_and_cancellation_preserved(tmp_path):
    """SW-003 + SW-005: an expired lease is reclaimed; a cancel request on the
    dead worker's job survives recovery and the job ends cancelled, not run."""
    settings = make_settings(tmp_path)
    db_path = settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    proc = _spawn("claim-die", db_path, 5.0, lease=3.0, timeout=30)
    assert proc.returncode == 75
    conn = sqlite3.connect(str(db_path))
    job_id = conn.execute("SELECT id FROM jobs WHERE state='running'").fetchone()[0]
    # human/operator cancels the job; then the owner dies before acting
    conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job_id,))
    # force the lease to expire (dead worker cannot renew it)
    conn.execute("UPDATE jobs SET lease_expires_at='2020-01-01T00:00:00.000+00:00' "
                 "WHERE id=?", (job_id,))
    conn.commit()
    conn.close()

    from samwise_companion.db import Database
    from samwise_companion.jobs.engine import JobEngine
    from samwise_companion.jobs.tasks import build_default_registry

    db = Database(db_path)
    engine = JobEngine(db, _stub_settings(lease=3.0), build_default_registry(),
                       poll_seconds=0.05, backoff_base_seconds=0.05, backoff_max_seconds=0.2)
    summary = engine.recover()
    assert summary["requeued"] == 1
    row = engine.get(job_id)
    assert row["state"] == "queued"
    assert row["cancel_requested"] == 1, "recovery must preserve cancellation intent"
    # a live worker now processes the queue: the job must end CANCELLED
    _spawn("run", db_path, 1.5, lease=3.0, timeout=30)
    final = engine.get(job_id)
    assert final["state"] == "cancelled", final["state"]
    assert final["result"] is None, "a cancelled job must not produce a result"


def test_graceful_stop_releases_leases(tmp_path):
    """SW-058: the worker must have ACTIVE jobs when it stops — graceful
    shutdown requeues the in-flight job immediately (no 30s lease wait) and the
    remaining queue stays intact."""
    settings = make_settings(tmp_path)
    db_path = settings.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(db_path)
    from samwise_companion.jobs.engine import JobEngine
    from samwise_companion.jobs.tasks import build_default_registry

    # seed jobs BEFORE the worker starts: one long delay job it will be
    # executing at stop time, plus work it cannot finish in time
    engine = JobEngine(db, _stub_settings(lease=30.0), build_default_registry())
    engine.submit("delay", {"seconds": 3.0, "label": "in-flight at stop"})
    for i in range(6):
        engine.submit("delay", {"seconds": 1.2, "label": f"queued-{i}"})

    proc = _spawn("run", db_path, 1.0, lease=30.0, timeout=40)
    assert proc.returncode == 0, proc.stderr[-500:]
    conn = sqlite3.connect(str(db_path))
    running = conn.execute("SELECT COUNT(*) FROM jobs WHERE state='running'").fetchone()[0]
    queued_left = conn.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0]
    released = conn.execute(
        "SELECT COUNT(*) FROM job_events WHERE event='released-on-shutdown'").fetchone()[0]
    conn.close()
    assert running == 0, f"{running} rows still running after graceful stop"
    assert released >= 1, "the in-flight job must be explicitly released on shutdown"
    assert queued_left >= 1, "unfinished work must remain queued for the next worker"
