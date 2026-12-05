"""Multiprocess worker helper for SW-003 qualification.

Run as a *separate operating-system process*:

    python tests/_worker_proc.py <mode> <db_path> <seconds> <release_dir> [job_kind] [seconds_arg]

Modes:
    run          start an engine, execute jobs for <seconds>, stop gracefully
    claim-die    submit + claim a long job, then die hard (simulates SIGKILL)
"""

from __future__ import annotations

import asyncio
import os
import sys

# make the release tree importable regardless of the caller's cwd
_RELEASE_DIR = sys.argv[4] if len(sys.argv) > 4 else "."
if _RELEASE_DIR not in sys.path:
    sys.path.insert(0, _RELEASE_DIR)


class WorkerSettings:
    """Minimal settings stub for a bare engine (no HTTP app)."""

    host = "127.0.0.1"
    port = 8787

    @property
    def heartbeat_interval_seconds(self) -> float:
        return max(self.job_lease_seconds / 3.0, 1.0)


def make_settings(lease: float):
    s = WorkerSettings()
    s.job_lease_seconds = lease
    return s


async def run_engine(db_path: str, seconds: float, release_dir: str, lease: float) -> None:
    from samwise_companion.db import Database
    from samwise_companion.jobs.engine import JobEngine
    from samwise_companion.jobs.tasks import build_default_registry

    db = Database(db_path)
    engine = JobEngine(db, make_settings(lease), build_default_registry(),
                       poll_seconds=0.05, backoff_base_seconds=0.05,
                       backoff_max_seconds=0.2, timeout_min_seconds=0.2,
                       lease_seconds=lease, max_concurrent_jobs=2)
    print(f"[worker {engine.owner_id}] starting", flush=True)
    await engine.start()
    await asyncio.sleep(seconds)
    await engine.stop()
    print(f"[worker {engine.owner_id}] stopped", flush=True)


def claim_and_die(db_path: str, release_dir: str, lease: float, job_seconds: float) -> None:
    """Submit + claim a long-running job and exit without cleanup (hard crash)."""
    from samwise_companion.db import Database
    from samwise_companion.jobs.engine import JobEngine
    from samwise_companion.jobs.tasks import build_default_registry

    db = Database(db_path)
    engine = JobEngine(db, make_settings(lease), build_default_registry(),
                       poll_seconds=0.05, lease_seconds=lease)
    row, _ = engine.submit("delay", {"seconds": job_seconds})
    claimed = engine._claim_next()
    print(f"[claim-die] job {claimed['id']} claimed by {engine.owner_id}; dying hard",
          flush=True)
    sys.stdout.flush()
    os._exit(75)  # no cleanup: the lease and running row stay behind


def main() -> None:
    mode = sys.argv[1]
    db_path = sys.argv[2]
    seconds = float(sys.argv[3])
    release_dir = sys.argv[4]
    lease = float(sys.argv[5]) if len(sys.argv) > 5 else 5.0
    if mode == "run":
        asyncio.run(run_engine(db_path, seconds, release_dir, lease))
    elif mode == "claim-die":
        claim_and_die(db_path, release_dir, lease, seconds)
    else:  # pragma: no cover
        raise SystemExit(f"unknown mode {mode}")


if __name__ == "__main__":
    main()
