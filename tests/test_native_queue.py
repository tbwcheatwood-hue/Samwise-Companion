"""Use real spawn, not fork/thread identity; prove both OS workers own work."""
import multiprocessing
import os
import sqlite3
from contextlib import closing

import pytest

from samwise_companion.config import Settings
from samwise_companion.db import Database
from samwise_companion.jobs.engine import JobEngine
from samwise_companion.jobs.tasks import build_default_registry
from samwise_companion.security import hash_pin


def _claim(db_path, barrier, out, release):
    with closing(Database(db_path)) as db:
        engine = JobEngine(db, Settings(data_dir=db_path.parent), build_default_registry())
        barrier.wait(15)
        row = engine._claim_next()
        out.put((os.getpid(), engine.owner_id, row["id"], row["attempts"]))
        assert release.wait(20)


def test_two_live_spawn_workers_hold_distinct_claims(tmp_path):
    path = tmp_path / "queue.sqlite"
    with closing(Database(path)) as db:
        engine = JobEngine(db, Settings(data_dir=tmp_path), build_default_registry())
        jobs = {engine.submit("echo", {"message": str(i)})[0]["id"] for i in range(2)}
        ctx = multiprocessing.get_context("spawn")
        out, gate, release = ctx.Queue(), ctx.Barrier(3), ctx.Event()
        procs = [ctx.Process(target=_claim, args=(path, gate, out, release)) for _ in range(2)]
        for proc in procs:
            proc.start()
        try:
            gate.wait(25)
            results = [out.get(timeout=15), out.get(timeout=15)]
            assert all(p.is_alive() for p in procs)
            assert {r[0] for r in results} == {p.pid for p in procs}
            assert {r[2] for r in results} == jobs
            assert len({r[1] for r in results}) == 2
            assert all(r[3] == 1 for r in results)
            rows = db.query_all("SELECT owner,id FROM jobs WHERE state='running'")
            assert {(r["owner"], r["id"]) for r in rows} == {(r[1], r[2]) for r in results}
            print("simultaneously live Windows-compatible spawn PIDs:", sorted(p.pid for p in procs))
        finally:
            release.set()
            for proc in procs:
                proc.join(10)
                if proc.is_alive():
                    proc.terminate()
                    proc.join(5)
            out.close()
            out.join_thread()
        assert [p.exitcode for p in procs] == [0, 0]
        assert db.scalar("PRAGMA integrity_check") == "ok"


def test_sqlite_abort_rolls_back_approval_on_disk(tmp_path):
    path = tmp_path / "queue.sqlite"
    with closing(Database(path)) as db:
        engine = JobEngine(db, Settings(data_dir=tmp_path), build_default_registry())
        db.set_meta("approval_pin_hash", hash_pin("2391"))
        row, _ = engine.submit("echo", {"message": "fixture"}, force_approval=True)
        job = row["id"]
        db.execute("""CREATE TRIGGER reject_update BEFORE UPDATE OF status ON approval_requests
                      WHEN NEW.status='approved' BEGIN SELECT RAISE(ABORT,'QA fault'); END""")
        with pytest.raises(sqlite3.DatabaseError, match="QA fault"):
            engine.approve(job, "2391")
    with closing(sqlite3.connect(path)) as independent:
        assert independent.execute("SELECT state,status FROM jobs JOIN approval_requests "
                                   "ON jobs.id=approval_requests.job_id WHERE jobs.id=?", (job,)
                                   ).fetchone() == ("pending-approval", "waiting")
        assert independent.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
