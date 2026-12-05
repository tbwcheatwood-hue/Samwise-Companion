"""Job state invariants on private SQLite fixtures; no HTTP or provider calls."""
import asyncio
import contextlib
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest
import samwise_companion
from samwise_companion import db as persistence
from samwise_companion.db import Database
from samwise_companion.jobs.engine import (
    ApprovalError, IdempotencyConflict, JobCancelled, JobContext, JobEngine, TaskSpec,
)
from samwise_companion.jobs.tasks import build_default_registry
from samwise_companion.security import hash_pin

PAST = "2000-01-01T00:00:00.000+00:00"
FUTURE = "2099-01-01T00:00:00.000+00:00"


@pytest.fixture
def worker(tmp_path):
    db = Database(tmp_path / "jobs.db")
    try:
        yield JobEngine(db, SimpleNamespace(), build_default_registry(), poll_seconds=0.02)
    finally:
        db.close()


def claim(w):
    row, _ = w.submit("echo", {"message": "sample"})
    claimed = w._claim_next()
    assert claimed["id"] == row["id"]
    return claimed


def context(w, row):
    return JobContext(w, row["id"], row["kind"], {}, row["attempts"], row["deadline_at"], w.db)


def test_sw066_stale_same_owner_failure_preserves_next_attempt(worker):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET attempts=attempts+1 WHERE id=?", (row["id"],))
    before = dict(worker.get(row["id"]))
    worker._handle_failure(row["id"], "RuntimeError", "old task", expected_owner=worker.owner_id,
                           expected_attempts=row["attempts"])
    assert dict(worker.get(row["id"])) == before
    assert "retry-scheduled" not in [e["event"] for e in worker.events(row["id"])]


@pytest.mark.parametrize("change", ["attempts=attempts+1", "state='queued', owner=NULL",
                                     "state='completed'", "lease_expires_at=NULL"])
def test_sw067_checkpoint_requires_exact_live_running_attempt(worker, change):
    row = claim(worker)
    ctx = context(worker, row)
    asyncio.run(ctx.checkpoint())
    worker.db.execute(f"UPDATE jobs SET {change} WHERE id=?", (row["id"],))
    with pytest.raises(JobCancelled):
        asyncio.run(ctx.checkpoint())


def test_sw067_lost_executor_does_not_author_terminal_outcome(worker):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET lease_expires_at=? WHERE id=?", (PAST, row["id"]))
    asyncio.run(worker._execute(row))
    assert worker.get(row["id"])["state"] == "running"
    assert not any(e["event"].startswith("finished-") for e in worker.events(row["id"]))


def test_sw068_recovery_preserves_live_exhausted_own_attempt(worker):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET max_attempts=attempts WHERE id=?", (row["id"],))
    stats = worker.recover()
    assert stats["left_running"] == 1 and stats["failed"] == 0
    assert worker.get(row["id"])["state"] == "running"


@pytest.mark.parametrize("observed_owner", ["peer", None])
def test_sw068_recovery_rechecks_renewal_from_other_process(worker, monkeypatch, observed_owner):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET owner=?, max_attempts=attempts, lease_expires_at=? "
                      "WHERE id=?", (observed_owner, PAST, row["id"]))
    query = worker.db.query_all
    snapshots = []

    def observe(sql, params=()):
        rows = query(sql, params)
        if "FROM jobs" in sql and "running" in sql and not snapshots:
            snapshots.extend(rows)
            # A separate OS process commits a fresh lease between observation and decision.
            subprocess.run([sys.executable, "-B", "-c",
                            "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); "
                            "c.execute('UPDATE jobs SET owner=?, lease_expires_at=? WHERE id=?',sys.argv[2:]); "
                            "c.commit(); c.close()", str(worker.db.path), "peer", FUTURE, row["id"]],
                           check=True, timeout=10)
        return rows

    monkeypatch.setattr(worker.db, "query_all", observe)
    stats = worker.recover()
    assert snapshots and stats["left_running"] == 1 and stats["failed"] == 0
    assert worker.get(row["id"])["state"] == "running"


def test_sw068_stale_reclaim_observation_has_no_effect_or_reclaim_event(worker):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET owner='peer', lease_expires_at=? WHERE id=?",
                      (PAST, row["id"]))
    observation = worker.get(row["id"])
    worker.db.execute("UPDATE jobs SET lease_expires_at=? WHERE id=?", (FUTURE, row["id"]))
    asyncio.run(worker._reclaim_overdue(observation))
    assert worker.get(row["id"])["state"] == "running"
    assert "reclaimed-abandoned-lease" not in [e["event"] for e in worker.events(row["id"])]


def test_sw069_sweeper_does_not_resurrect_expired_untracked_row(worker, monkeypatch):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET lease_expires_at=? WHERE id=?", (PAST, row["id"]))
    intervals = []
    worker._lease_seconds = 1.0
    worker._running = True

    async def tick(interval):
        intervals.append(interval)
        if len(intervals) == 2:
            worker._running = False

    monkeypatch.setattr(asyncio, "sleep", tick)
    asyncio.run(worker._sweeper_loop())
    current = worker.get(row["id"])
    assert current["state"] != "running" or current["lease_expires_at"] == PAST
    assert 0 < intervals[0] < worker._lease_seconds


def test_sw069_active_worker_renews_short_lease_under_peer_recovery(worker):
    async def exercise():
        worker._lease_seconds = 1.0
        started, release = asyncio.Event(), asyncio.Event()

        async def hold(ctx):
            started.set()
            await release.wait()
            await ctx.checkpoint()
            return {"done": True}

        worker.registry.register(TaskSpec("hold", "Hold", "Wait for local peer", run_fn=hold))
        row, _ = worker.submit("hold", {})
        await worker.start()
        try:
            await started.wait()
            initial = worker.get(row["id"])
            await asyncio.sleep(.75)
            current = worker.get(row["id"])
            assert current["lease_expires_at"] > initial["lease_expires_at"]
            result = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-B", "-c",
                                 "from samwise_companion.db import Database; "
                                 "from samwise_companion.jobs.engine import JobEngine; "
                                 "from samwise_companion.jobs.tasks import build_default_registry; "
                                 "import sys; d=Database(sys.argv[1]); "
                                 "stats=JobEngine(d,None,build_default_registry()).recover(); "
                                 "print(stats['left_running'],stats['requeued']); d.close()", str(worker.db.path)],
                cwd=Path(samwise_companion.__file__).resolve().parents[1],
                check=True, timeout=8, capture_output=True, text=True)
            assert result.stdout.strip() == "1 0"
            release.set()
            while worker.get(row["id"])["state"] == "running":
                await asyncio.sleep(.04)
            final = worker.get(row["id"])
            assert final["state"] == "completed" and final["attempts"] == 1
        finally:
            release.set()
            await worker.stop()

    asyncio.run(asyncio.wait_for(exercise(), timeout=12))


@pytest.mark.parametrize("outcome", ["completion", "timeout"])
def test_sw070_accepted_cancel_wins_final_outcome(worker, outcome):
    row = claim(worker)
    assert worker.request_cancel(row["id"]) == (True, "cancelling")
    fence = dict(expected_owner=worker.owner_id, expected_attempts=row["attempts"])
    if outcome == "completion":
        worker._finish(row["id"], "completed", result='{"late":true}', **fence)
    else:
        worker._handle_failure(row["id"], "TimeoutError", "timeout", timeout=True, **fence)
    final = worker.get(row["id"])
    assert final["state"] == "cancelled" and final["result"] is None and final["cancel_requested"]
    assert worker.events(row["id"])[-1]["event"] == "finished-cancelled"


def test_sw070_pending_cancel_closes_waiting_decision(worker):
    row, _ = worker.submit("echo", {"message": "x"}, force_approval=True)
    assert worker.request_cancel(row["id"]) == (True, "cancelled")
    request = worker.approval_request(row["id"])
    assert request["status"] == "cancelled" and request["decided_at"]


@pytest.mark.parametrize("action", ["approve", "deny"])
@pytest.mark.parametrize("change", ["expiry", "payload", "rotated-pin"])
def test_sw071_decision_uses_final_locked_snapshot(worker, monkeypatch, action, change):
    pin = "4173"  # disposable local fixture only
    worker.db.set_meta("approval_pin_hash", hash_pin(pin))
    row, _ = worker.submit("echo", {"message": "review"}, force_approval=True)
    original = worker.db.transaction

    @contextlib.contextmanager
    def before_lock():
        with contextlib.closing(sqlite3.connect(worker.db.path, isolation_level=None)) as peer:
            if change == "expiry":
                peer.execute("UPDATE approval_requests SET expires_at=? WHERE job_id=?",
                             (PAST, row["id"]))
            elif change == "payload":
                peer.execute("UPDATE jobs SET payload=? WHERE id=?",
                             ('{"message":"revision","repeat":1}', row["id"]))
            else:
                peer.execute("UPDATE meta SET value=? WHERE key='approval_pin_hash'", (hash_pin("1938"),))
        with original() as conn:
            yield conn

    monkeypatch.setattr(worker.db, "transaction", before_lock)
    with pytest.raises(ApprovalError):
        getattr(worker, action)(row["id"], pin)
    assert worker.get(row["id"])["state"] == "pending-approval"
    assert worker.approval_request(row["id"])["status"] == "waiting"


@pytest.mark.parametrize("action", ["approve", "deny"])
@pytest.mark.parametrize("fault", ["expiry", "payload"])
def test_sw071_final_decision_write_rolls_back_both_rows(worker, action, fault):
    worker.db.set_meta("approval_pin_hash", hash_pin("4173"))
    row, _ = worker.submit("echo", {"message": "review"}, force_approval=True)
    # Inject a changed value between the two writes within SQLite itself.
    change = (f"UPDATE approval_requests SET expires_at='{PAST}' WHERE job_id=NEW.id" if fault == "expiry"
              else """UPDATE jobs SET payload='{"message":"revision","repeat":1}' WHERE id=NEW.id""")
    worker.db.execute(f"""CREATE TRIGGER review_fault AFTER UPDATE OF state ON jobs
        WHEN OLD.state='pending-approval' BEGIN {change}; END""")
    with pytest.raises(ApprovalError, match="expired or changed"):
        getattr(worker, action)(row["id"], "4173")
    assert worker.get(row["id"])["state"] == "pending-approval"
    assert worker.approval_request(row["id"])["status"] == "waiting"


@pytest.mark.parametrize("cancel", [True, False])
def test_restart_or_stop_cannot_exceed_budget(worker, cancel):
    row = claim(worker)
    worker.db.execute("UPDATE jobs SET max_attempts=attempts WHERE id=?", (row["id"],))
    if cancel:
        worker.request_cancel(row["id"])
    worker.release_owned_leases()
    assert worker._claim_next() is None
    final = worker.get(row["id"])
    assert final["attempts"] == 1 and final["state"] == ("cancelled" if cancel else "failed")


def test_legacy_key_requires_proven_request_equivalence(worker):
    row, _ = worker.submit("echo", {"message": "sample"}, idempotency_key="k")
    sql = "UPDATE jobs SET payload_fingerprint=NULL, payload=?, timeout_seconds=NULL WHERE id=?"
    worker.db.execute(sql, ("{", row["id"]))
    with pytest.raises(IdempotencyConflict):
        worker.submit("echo", {"message": "sample"}, idempotency_key="k")
    worker.db.execute(sql, ('{"message":"sample"}', row["id"]))
    same, created = worker.submit("echo", {"message": "sample"}, idempotency_key="k")
    assert not created and same["id"] == row["id"] and worker.get(row["id"])["payload_fingerprint"]


def test_migration_fault_rolls_back_schema_and_data(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.executescript(persistence.SCHEMA)
        conn.execute("DROP INDEX idx_jobs_owner")
        for column in ("owner", "lease_expires_at", "payload_fingerprint"):
            conn.execute(f"ALTER TABLE jobs DROP COLUMN {column}")
        conn.execute("DROP TABLE approval_requests")
        conn.execute("INSERT INTO meta VALUES('schema_version','1')")
        conn.execute("INSERT INTO jobs(id,kind,payload,created_at) VALUES('sample','echo','{}','now')")
        conn.commit()
        def schema():
            return conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
        before = schema()
        with monkeypatch.context() as m:
            m.setattr(persistence, "V2_MIGRATION",
                      [*persistence.V2_MIGRATION, "CREATE INDEX injected ON nonexistent(x)"])
            with pytest.raises(sqlite3.OperationalError):
                Database(path)
        assert schema() == before and conn.execute("SELECT value FROM meta").fetchall() == [("1",)]
    with contextlib.closing(Database(path)) as migrated:
        assert migrated.get_meta("schema_version") == "2"
        assert migrated.scalar("SELECT COUNT(*) FROM jobs WHERE id='sample'") == 1
