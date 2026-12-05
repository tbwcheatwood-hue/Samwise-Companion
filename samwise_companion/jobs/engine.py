"""Durable job engine on SQLite.

Design notes
------------
* **Durability** — jobs live in the ``jobs`` table before, during and after
  execution. A crash or restart cannot lose a queued job; jobs left ``running``
  by a dead process are requeued only after their **worker lease** expires
  (SW-003), so a live worker on the same database never has its work stolen.
* **Worker ownership & leases** — every claim stamps ``owner`` (a unique
  per-process id) and ``lease_expires_at``. A background sweeper renews the
  leases of this process's running jobs (heartbeat = lease/3). Recovery (and
  the sweeper) may reclaim a running job only when its lease has expired.
  Graceful shutdown releases leases immediately. This makes multi-process
  operation on one database safe for persisted outcomes. An interrupted
  attempt can run again; external effects must tolerate at-least-once delivery.
* **Atomic claiming** — a claim is a single ``BEGIN IMMEDIATE`` transaction
  that selects one ``queued`` row and updates it to ``running`` guarded by
  ``WHERE state='queued'``; only the winner's ``rowcount`` is 1.
* **Bounded retries** — each job carries ``max_attempts``; failed attempts are
  re-queued with exponential backoff (capped) until the budget is exhausted.
* **Cancellation intent is durable** (SW-005) — ``cancel_requested`` is never
  cleared by requeue, retry, claim or recovery; the executor's checkpoint
  converts it into a ``cancelled`` outcome at the first opportunity.
* **Timeouts** — every execution runs under ``asyncio.wait_for`` with a
  per-job deadline persisted in ``deadline_at``.
* **Idempotency is payload-bound** (SW-004) — the canonical fingerprint of
  (kind, normalized payload) is stored with the job. A repeated key with the
  same fingerprint returns the original job; a different fingerprint is an
  explicit :class:`IdempotencyConflict`.
* **Approvals are bound and single-use** (SW-001) — approval-requiring jobs
  create an ``approval_requests`` row carrying the payload hash and an expiry.
  Release requires the human PIN, an unexpired waiting request, and an
  unchanged payload; a decision is final (single-use).
* **Concurrency cap** (SW-012) — at most ``max_concurrent_jobs`` execute
  simultaneously in this process; the rest wait in the durable queue.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import socket
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Awaitable

from samwise_companion.adapters.base import AdapterError
from samwise_companion.db import Database, iso_in, utcnow_iso
from samwise_companion.diagnostics import record_failure
from samwise_companion.security import audit, verify_pin

JOB_STATES = ("queued", "running", "completed", "failed", "cancelled", "pending-approval")
_SELF = object()   # fence to this engine's owner_id (safe default)
TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
# Compare against SQLite's clock *at the write*, using the storage format of utcnow_iso().
_SQL_NOW = "strftime('%Y-%m-%dT%H:%M:%f+00:00','now')"


class UnknownJobKind(KeyError):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


class PayloadError(ValueError):
    """Raised when a job payload fails schema validation (permanent failure)."""


class IdempotencyConflict(RuntimeError):
    """A used idempotency key was presented with a different request (SW-004)."""

    def __init__(self, job_id: str):
        super().__init__(
            f"idempotency key was already used by job {job_id} with a different "
            f"request; reuse it only for identical retries"
        )
        self.job_id = job_id


class AdapterDisabledError(RuntimeError):
    """Operation exists but its adapter is disabled (explicit allowlist)."""


class AdapterProtocolError(AdapterError):
    """A provider response violated its expected shape (controlled failure)."""


class ApprovalError(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class JobCancelled(Exception):
    """Raised inside an executor when cancellation is detected."""


class LeaseLost(JobCancelled):
    """Stop working silently: a stale executor has no authority to finish."""


# ---------------------------------------------------------------------------
# Task specs
# ---------------------------------------------------------------------------

@dataclass
class JobContext:
    """Execution context handed to task executors."""

    engine: "JobEngine"
    job_id: str
    kind: str
    payload: dict[str, Any]
    attempts: int
    deadline_at: str | None
    db: Database
    _cancel_requested: bool = False

    async def checkpoint(self) -> None:
        """Raise :class:`JobCancelled` if the job was cancelled or timed out.

        Executors must call this regularly so cancellation and deadlines are
        honored without relying on exception mechanics. ``cancel_requested``
        is never cleared by the engine until the job reaches a terminal state,
        so intent survives requeues, crashes and restarts (SW-005).
        """
        row = self.db.query_one(
            "SELECT cancel_requested, deadline_at, state, owner, attempts, lease_expires_at "
            "FROM jobs WHERE id = ?", (self.job_id,)
        )
        now = utcnow_iso()
        if (row is None or row["state"] != "running" or row["owner"] != self.engine.owner_id
                or row["attempts"] != self.attempts or not row["lease_expires_at"]
                or row["lease_expires_at"] <= now):
            raise LeaseLost("lease lost: this attempt is no longer the live running owner")
        if row["cancel_requested"]:
            self._cancel_requested = True
            raise JobCancelled("cancel requested")
        if row["deadline_at"] and row["deadline_at"] <= now:
            raise asyncio.TimeoutError("deadline exceeded")


@dataclass
class TaskSpec:
    """A registered, deterministic job type (an operation allowlist entry)."""

    kind: str
    title: str
    description: str
    default_timeout_seconds: float = 30.0
    requires_approval: bool = False
    approval_notice: str = ""
    enabled_fn: Callable[[], bool] | None = None
    disabled_message: str = "this operation is disabled"
    validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    run_fn: Callable[[JobContext], Awaitable[dict[str, Any]]] | None = None

    def is_enabled(self) -> bool:
        return True if self.enabled_fn is None else bool(self.enabled_fn())

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.validate_fn is None:
            return dict(payload)
        return self.validate_fn(dict(payload))

    async def run(self, ctx: JobContext) -> dict[str, Any]:
        if self.run_fn is None:  # pragma: no cover - specs always provide run
            raise RuntimeError(f"task {self.kind} has no executor")
        return await self.run_fn(ctx)


class TaskRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, TaskSpec] = {}

    def register(self, spec: TaskSpec) -> None:
        self._specs[spec.kind] = spec

    def get(self, kind: str) -> TaskSpec | None:
        return self._specs.get(kind)

    def require(self, kind: str) -> TaskSpec:
        spec = self._specs.get(kind)
        if spec is None:
            raise UnknownJobKind(kind)
        return spec

    def list(self) -> list[TaskSpec]:
        return sorted(self._specs.values(), key=lambda s: s.kind)


def compute_request_fingerprint(kind: str, payload: dict[str, Any], *,
                                timeout_seconds: float | None, source: str) -> str:
    """Canonical request fingerprint (SW-029): binds the idempotency key to the
    kind, normalized payload AND the execution parameters that change what will
    actually run (clamped timeout, authorization surface/source)."""
    from samwise_companion.security import json_dumps
    import hashlib

    canonical = json_dumps({
        "kind": kind,
        "payload": payload,
        "timeout_seconds": round(float(timeout_seconds), 3) if timeout_seconds is not None else None,
        "source": source,
    })
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def new_owner_id() -> str:
    """Unique worker identity for lease ownership (per process instance)."""
    host = socket.gethostname()[:24]
    return f"{host}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class JobEngine:
    def __init__(
        self,
        db: Database,
        settings,
        registry: TaskRegistry,
        *,
        default_max_attempts: int = 3,
        poll_seconds: float = 0.25,
        backoff_base_seconds: float = 1.0,
        backoff_max_seconds: float = 30.0,
        timeout_min_seconds: float = 1.0,
        timeout_max_seconds: float = 600.0,
        lease_seconds: float = 30.0,
        max_concurrent_jobs: int = 4,
        approval_ttl_seconds: int = 900,
    ):
        self.db = db
        self.settings = settings
        self.registry = registry
        self._max_attempts = max(1, default_max_attempts)
        self._poll_seconds = poll_seconds
        self._backoff_base = backoff_base_seconds
        self._backoff_max = backoff_max_seconds
        self._timeout_min = timeout_min_seconds
        self._timeout_max = timeout_max_seconds
        self._lease_seconds = lease_seconds
        self._max_concurrent = max(1, max_concurrent_jobs)
        self._approval_ttl = approval_ttl_seconds
        self.owner_id = new_owner_id()
        self._worker_task: asyncio.Task | None = None
        self._sweeper_task: asyncio.Task | None = None
        self._inflight: dict[tuple[str, int], asyncio.Task] = {}
        self._wakeup = asyncio.Event()
        self._running = False

    # -- submission -------------------------------------------------------
    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        timeout_seconds: float | None = None,
        source: str = "api",
        session_id: str | None = None,
        force_approval: bool = False,
    ) -> tuple[Any, bool]:
        """Create a job. Returns ``(row, created)``.

        ``force_approval`` exists for qualification tests and future human
        workflows; the HTTP API never sets it.
        """
        spec = self.registry.require(kind)  # UnknownJobKind
        if not isinstance(payload, dict):
            raise PayloadError("payload must be a JSON object")
        if not spec.is_enabled():
            raise AdapterDisabledError(spec.disabled_message)
        normalized = spec.validate(payload)
        timeout = self.clamp_timeout(timeout_seconds, spec.default_timeout_seconds)

        job_id = "job_" + uuid.uuid4().hex
        requires_approval = spec.requires_approval or force_approval
        state = "pending-approval" if requires_approval else "queued"
        approval_token = secrets.token_urlsafe(16) if requires_approval else None
        fingerprint = compute_request_fingerprint(kind, normalized, timeout_seconds=timeout,
                                                  source=source)
        # Serialize key lookup/backfill with insertion: no second, weaker
        # conflict path is needed for simultaneous submissions.
        with self.db.transaction() as conn:
            if idempotency_key is not None:
                existing = conn.execute("SELECT * FROM jobs WHERE idempotency_key=?",
                                        (idempotency_key,)).fetchone()
                if existing is not None:
                    if (existing["kind"] != kind or
                            bool(existing["requires_approval"]) != bool(requires_approval)):
                        raise IdempotencyConflict(existing["id"])
                    stored = existing["payload_fingerprint"]
                    if stored is None:
                        try:
                            old_payload = json.loads(existing["payload"])
                            if not isinstance(old_payload, dict):
                                raise ValueError("not a JSON object")
                            stored = compute_request_fingerprint(
                                kind, spec.validate(old_payload), timeout_seconds=self.clamp_timeout(
                                    existing["timeout_seconds"], spec.default_timeout_seconds),
                                source=existing["source"])
                        except (TypeError, ValueError, RecursionError, OverflowError):
                            raise IdempotencyConflict(existing["id"]) from None
                    if stored != fingerprint:
                        raise IdempotencyConflict(existing["id"])
                    if existing["payload_fingerprint"] is None:
                        conn.execute("UPDATE jobs SET payload_fingerprint=? WHERE id=?",
                                     (stored, existing["id"]))
                        existing = conn.execute("SELECT * FROM jobs WHERE id=?", (existing["id"],)).fetchone()
                    return existing, False
            now = utcnow_iso()
            conn.execute(
                "INSERT INTO jobs(id, kind, payload, state, priority, max_attempts, timeout_seconds, "
                "idempotency_key, payload_fingerprint, requires_approval, approval_token, "
                "source, session_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, kind, self._json(normalized), state, 5, self._max_attempts, timeout,
                 idempotency_key, fingerprint, int(requires_approval), approval_token, source, session_id, now))
            if requires_approval:
                request_id = "apr_" + uuid.uuid4().hex[:12]
                conn.execute(
                    "INSERT INTO approval_requests(id, job_id, kind, payload_hash, status, "
                    "created_at, expires_at) VALUES(?,?,?,?, 'waiting', ?, ?)",
                    (request_id, job_id, kind, fingerprint, now, iso_in(self._approval_ttl)))
            self._event(job_id, "created", f"state={state} kind={kind}")
        row = self.get(job_id)
        self._notify()
        return row, True

    def clamp_timeout(self, seconds: float | None, default: float) -> float:
        value = default if seconds is None else float(seconds)
        return float(min(max(value, self._timeout_min), self._timeout_max))

    # -- queries ----------------------------------------------------------
    def get(self, job_id: str):
        return self.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    def approval_request(self, job_id: str):
        return self.db.query_one(
            "SELECT * FROM approval_requests WHERE job_id = ?", (job_id,)
        )

    def list(self, *, state: str | None = None, kind: str | None = None, limit: int = 100):
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM jobs"
        clauses, params = [], []
        if state:
            clauses.append("state = ?")
            params.append(state)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)
        return self.db.query_all(sql, tuple(params))

    def events(self, job_id: str):
        return self.db.query_all(
            "SELECT * FROM job_events WHERE job_id = ? ORDER BY id ASC", (job_id,)
        )

    # -- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        self.recover()
        self._running = True
        self._worker_task = asyncio.create_task(self._worker_loop(), name="job-worker")
        self._sweeper_task = asyncio.create_task(self._sweeper_loop(), name="job-sweeper")

    async def stop(self) -> None:
        self._running = False
        self._notify()
        for name in ("_worker_task", "_sweeper_task"):
            task = getattr(self, name)
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                setattr(self, name, None)
        inflight = list(self._inflight.values())
        for task in inflight:
            task.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
        self._inflight.clear()
        self.release_owned_leases()

    def release_owned_leases(self) -> None:
        """Graceful shutdown: requeue jobs this process was executing.

        Cancellation intent is preserved; a queued ``cancel_requested`` job is
        cancelled at the next executor checkpoint, never executed (SW-005).
        """
        rows = self.db.query_all(
            "SELECT id, attempts, max_attempts FROM jobs WHERE state='running' AND owner=?",
            (self.owner_id,),
        )
        for row in rows:
            if row["attempts"] >= row["max_attempts"]:
                self._transition_attempt(row["id"], "failed", self.owner_id, row["attempts"],
                                         error=self._json({"type": "RestartInterrupted",
                                                           "message": "stopped; retry budget exhausted"}),
                                         policy="shutdown")
                continue
            cur = self.db.execute(
                "UPDATE jobs SET state='queued', owner=NULL, lease_expires_at=NULL, "
                "next_attempt_at=NULL, deadline_at=NULL "
                "WHERE id=? AND state='running' AND owner=? AND attempts=? AND attempts<max_attempts",
                (row["id"], self.owner_id, row["attempts"]),
            )
            if cur.rowcount:
                self._event(row["id"], "released-on-shutdown", f"owner {self.owner_id} stopped cleanly")
        if rows:
            self._notify()

    def recover(self) -> dict[str, int]:
        """Restart recovery under lease semantics (SW-003, SW-005).

        ``running`` rows are touched only when their lease has expired (or is
        absent — e.g. v0.1.0-era rows), meaning no live worker owns them.
        Requeueing preserves ``cancel_requested``; an exhausted retry budget
        still fails with an explicit "interrupted by restart" error. Jobs with
        live leases held by other workers are left strictly alone.
        """
        now = utcnow_iso()
        requeued = failed = left = cancelled = 0
        rows = self.db.query_all("SELECT * FROM jobs WHERE state = 'running'")
        for row in rows:
            lease = row["lease_expires_at"]
            owner = row["owner"]
            live_lease = bool(lease and lease > now and owner is not None)
            if live_lease:
                left += 1  # another worker may be executing it right now
                continue
            if row["attempts"] >= row["max_attempts"]:
                outcome = self._transition_attempt(
                    row["id"], "failed", owner, row["attempts"], policy="abandoned",
                    error=self._json({"type": "RestartInterrupted", "message":
                                      "job was running when its worker stopped; retry budget exhausted"}))
                failed += outcome == "failed"
                cancelled += outcome == "cancelled"
                left += outcome is None
                continue
            # SW-005: cancel_requested is intentionally NOT reset here.
            # SW-028: statistics come from the UPDATE rowcount, never from the
            # SELECT — a row changed concurrently between read and write is
            # honestly reported as left untouched.
            cur = self.db.execute(
                "UPDATE jobs SET state = 'queued', next_attempt_at = ?, "
                "deadline_at = NULL, owner = NULL, lease_expires_at = NULL "
                "WHERE id = ? AND state = 'running' "
                "AND owner IS ? AND attempts = ? AND attempts < max_attempts "
                "AND (owner IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?)",
                (now, row["id"], owner, row["attempts"], now),
            )
            if cur.rowcount:
                self._event(row["id"], "requeued-after-restart",
                            f"attempt {row['attempts']} survived a worker stop "
                            f"(cancel intent preserved: {bool(row['cancel_requested'])})")
                requeued += 1
            else:
                left += 1
        summary = {"requeued": requeued, "failed": failed, "left_running": left, "cancelled": cancelled}
        audit(self.db, actor="system", action="jobs.recovered", detail=summary)
        return summary

    # -- claiming ----------------------------------------------------------
    def _claim_next(self):
        """Atomically claim the next queued job. Returns the claimed row.

        ``cancel_requested`` is preserved across the claim (SW-005): an
        executor that starts on such a job cancels it at the first checkpoint.
        """
        with self.db.transaction() as conn:
            now = utcnow_iso()
            row = conn.execute(
                "SELECT * FROM jobs WHERE state = 'queued' "
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                "ORDER BY priority ASC, created_at ASC LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                return None
            if row["attempts"] >= row["max_attempts"]:
                # Older releases could requeue even on the last graceful stop.
                state = "cancelled" if row["cancel_requested"] else "failed"
                conn.execute("UPDATE jobs SET state=?, finished_at=?, error=?, owner=NULL, "
                             "lease_expires_at=NULL, deadline_at=NULL, next_attempt_at=NULL "
                             "WHERE id=? AND state='queued'", (state, now, self._json({
                                 "reason": "cancel requested" if row["cancel_requested"] else
                                           "legacy queued job has exhausted its retry budget"
                             }), row["id"]))
                self._event(row["id"], f"finished-{state}", "queued job already exhausted budget")
                return None
            spec = self.registry.get(row["kind"])
            timeout = self.clamp_timeout(row["timeout_seconds"],
                                         spec.default_timeout_seconds if spec else 30.0)
            deadline = iso_in(timeout)
            lease = iso_in(self._lease_seconds)
            cur = conn.execute(
                "UPDATE jobs SET state = 'running', attempts = attempts + 1, started_at = ?, "
                "heartbeat_at = ?, deadline_at = ?, next_attempt_at = NULL, error = NULL, "
                "owner = ?, lease_expires_at = ? "
                "WHERE id = ? AND state = 'queued'",
                (now, now, deadline, self.owner_id, lease, row["id"]),
            )
            if cur.rowcount != 1:  # pragma: no cover - another claimer won
                return None
            claimed = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
        self._event(row["id"], "claimed",
                    f"attempt {claimed['attempts']} owner={self.owner_id} deadline={deadline}")
        return claimed

    # -- worker ------------------------------------------------------------
    async def _worker_loop(self) -> None:
        while self._running:
            if len(self._inflight) >= self._max_concurrent:
                # Concurrency cap (SW-012): wait for a slot instead of claiming.
                self._wakeup.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wakeup.wait(), timeout=max(self._poll_seconds, 0.1))
                continue
            try:
                row = self._claim_next()
            except Exception as exc:  # pragma: no cover - keep worker alive
                audit(self.db, actor="system", action="worker.claim_error",
                      detail=f"{type(exc).__name__}: {exc}")
                row = None
            if row is None:
                self._wakeup.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wakeup.wait(), timeout=self._poll_seconds)
                continue
            task = asyncio.create_task(self._execute(row), name=f"job:{row['id']}")
            key = (row["id"], int(row["attempts"]))
            self._inflight[key] = task
            task.add_done_callback(lambda _t, k=key: self._inflight.pop(k, None))

    def _renew_leases(self) -> None:
        active = [key for key, task in self._inflight.items() if not task.done()]
        if not active:
            return
        # Acquire the writer lock *before* sampling time. Never resurrect an
        # expired lease or renew an older/newer attempt of the same job.
        with self.db.transaction() as conn:
            now, until = utcnow_iso(), iso_in(self._lease_seconds)
            conn.executemany(
                "UPDATE jobs SET lease_expires_at=?, heartbeat_at=? WHERE id=? AND attempts=? "
                f"AND state='running' AND owner=? AND lease_expires_at>{_SQL_NOW}",
                [(until, now, jid, attempt, self.owner_id) for jid, attempt in active],
            )

    async def _sweeper_loop(self) -> None:
        """Heartbeat leases, expire approvals, reclaim abandoned work."""
        from samwise_companion.security import purge_expired_sessions

        while self._running:
            await asyncio.sleep(self._lease_seconds / 3.0)
            if not self._running:
                return
            try:
                self._renew_leases()
                now = utcnow_iso()
                # 2. Expire undecided approval requests; park their jobs.
                self._expire_stale_approvals()
                # 3. Safety net for stuck/abandoned running rows:
                #    deadline long past (our own stuck executor) or an expired
                #    lease (crashed foreign worker).
                overdue = self.db.query_all(
                    "SELECT * FROM jobs WHERE state = 'running' AND ("
                    "  (owner = ? AND deadline_at IS NOT NULL AND deadline_at <= ?)"
                    "  OR owner IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?"
                    ")",
                    (self.owner_id, iso_in(-30.0), now),
                )
                for row in overdue:
                    await self._reclaim_overdue(row)
                purge_expired_sessions(self.db)
            except Exception as exc:  # pragma: no cover
                audit(self.db, actor="system", action="sweeper.error",
                      detail=f"{type(exc).__name__}: {exc}")

    async def _reclaim_overdue(self, row) -> None:
        """Only reclaim a still-abandoned attempt, and only stop its exact task."""
        job_id = row["id"]
        owner, attempt = row["owner"], row["attempts"]
        task = self._inflight.get((job_id, attempt)) if owner == self.owner_id else None
        if task is not None:
            # Do not signal a valid renewed/replacement task. Drain the exact
            # task before *we* publish retry eligibility; never await the task
            # holding the SQLite writer lock. Recheck eligibility after await.
            fence = self._attempt_fence(owner, "overdue")
            with self.db.transaction() as conn:
                if not conn.execute(f"SELECT 1 FROM jobs WHERE {fence}",
                                    (job_id, owner, attempt)).fetchone():
                    return
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        outcome = self._transition_attempt(
            job_id, "retry", owner, attempt, policy="overdue",
            error=self._json({"type": "TimeoutError", "message": "job exceeded its deadline/lease",
                              "attempts": attempt}))
        if outcome is None:
            return
        if row["owner"] != self.owner_id:
            self._event(job_id, "reclaimed-abandoned-lease",
                        f"owner {row['owner']} lease expired; outcome={outcome}")
            audit(self.db, actor="system", action="worker.lease_reclaimed",
                  detail={"job_id": job_id, "previous_owner": row["owner"]})

    def _expire_stale_approvals(self) -> None:
        now = utcnow_iso()
        expired = "(julianday(expires_at) IS NULL OR julianday(expires_at) <= julianday('now'))"
        stale = self.db.query_all(f"SELECT * FROM approval_requests WHERE status='waiting' AND {expired}")
        for request in stale:
            # SW-019: decision + job park are one transaction.
            with self.db.transaction() as conn:
                cur = conn.execute(
                    "UPDATE approval_requests SET status = 'expired', decided_at = ? "
                    f"WHERE id = ? AND job_id = ? AND status = 'waiting' AND {expired}",
                    (now, request["id"], request["job_id"]),
                )
                if not cur.rowcount:
                    continue  # decided concurrently inside the transaction
                conn.execute(
                    "UPDATE jobs SET state = 'cancelled', error = ?, finished_at = ?, "
                    "deadline_at = NULL "
                    "WHERE id = ? AND state = 'pending-approval'",
                    (self._json({"reason": "approval request expired without a human decision"}),
                     now, request["job_id"]),
                )
            self._event(request["job_id"], "approval-expired",
                        f"request {request['id']} expired at {now}")
            audit(self.db, actor="system", action="approval.expired",
                  detail={"job_id": request["job_id"], "request_id": request["id"]})
        # SW-027 safety net: pending-approval jobs WITHOUT a live waiting request
        # (e.g. created by a pre-transactional bug) can never be approved and
        # never expire — park them explicitly.
        orphans = self.db.query_all(
            "SELECT j.id FROM jobs j "
            "LEFT JOIN approval_requests a ON a.job_id = j.id AND a.status = 'waiting' "
            "WHERE j.state = 'pending-approval' AND a.id IS NULL",
        )
        for orphan in orphans:
            with self.db.transaction() as conn:
                cur = conn.execute(
                    "UPDATE jobs SET state = 'cancelled', error = ?, finished_at = ?, "
                    "deadline_at = NULL WHERE id = ? AND state = 'pending-approval' "
                    "AND NOT EXISTS (SELECT 1 FROM approval_requests WHERE job_id=jobs.id "
                    "AND status='waiting')",
                    (self._json({"reason": "approval request missing; job parked by "
                                           "integrity safety net"}), now, orphan["id"]),
                )
                if not cur.rowcount:
                    continue
            self._event(orphan["id"], "approval-orphan-cancelled",
                        "pending-approval job without a waiting request was cancelled")
            audit(self.db, actor="system", action="approval.orphan_cancelled",
                  detail={"job_id": orphan["id"]})

    async def _execute(self, row) -> None:
        spec = self.registry.get(row["kind"])
        job_id = row["id"]
        attempts = int(row["attempts"])  # post-claim; fencing token (SW-017)
        timeout = self.clamp_timeout(
            row["timeout_seconds"],
            spec.default_timeout_seconds if spec else 30.0,
        )
        if spec is None:  # pragma: no cover - kind vanished from registry
            self._finish(job_id, "failed", error=self._json(
                {"type": "UnknownJobKind", "message": f"kind {row['kind']} not registered"}),
                expected_owner=self.owner_id, expected_attempts=attempts)
            return
        try:
            payload = json.loads(row["payload"])
            ctx = JobContext(
                engine=self, job_id=job_id, kind=row["kind"], payload=payload,
                attempts=int(row["attempts"]), deadline_at=row["deadline_at"], db=self.db,
            )
            await ctx.checkpoint()
            result = await asyncio.wait_for(spec.run(ctx), timeout=timeout)
            await ctx.checkpoint()
            if not self._finish(job_id, "completed", result=self._json(result),
                                expected_owner=self.owner_id, expected_attempts=attempts):
                # The deadline may have crossed during the final SQL statement.
                # The same fence makes this a no-op if ownership changed instead.
                self._handle_failure(job_id, "TimeoutError", "job exceeded its timeout",
                                     expected_owner=self.owner_id, expected_attempts=attempts)
        except LeaseLost:
            return  # Only the current owner or recovery may resolve this attempt.
        except JobCancelled as exc:
            self._finish(job_id, "cancelled", error=self._json({"reason": str(exc)}),
                         expected_owner=self.owner_id, expected_attempts=attempts)
        except asyncio.TimeoutError:
            self._handle_failure(job_id, "TimeoutError",
                                 f"job exceeded its timeout of {timeout:.1f}s", timeout=True,
                                 expected_owner=self.owner_id, expected_attempts=attempts)
        except PayloadError as exc:
            self._finish(job_id, "failed", error=self._json(
                {"type": "PayloadError", "message": str(exc), "attempts": attempts}),
                expected_owner=self.owner_id, expected_attempts=attempts)
        except asyncio.CancelledError:
            # Cancellation of the asyncio task itself: either engine shutdown
            # (stop() releases immediately) or sweeper reclaim (which awaits
            # this task before publishing the retry). Nothing to do here.
            raise
        except Exception as exc:
            self._handle_failure(job_id, type(exc).__name__, str(exc),
                                 expected_owner=self.owner_id, expected_attempts=attempts)
        finally:
            self._notify()

    # -- outcomes -----------------------------------------------------------
    def _handle_failure(self, job_id: str, etype: str, message: str, *, timeout: bool = False,
                        expected_owner=_SELF, expected_attempts: int | None = None) -> None:
        self._transition_attempt(job_id, "retry", expected_owner, expected_attempts,
                                 error=self._json({"type": etype, "message": message,
                                                   "attempts": expected_attempts}))

    def _finish(self, job_id: str, state: str, *, result: str | None = None,
                error: str | None = None, expected_owner=_SELF,
                expected_attempts: int | None = None) -> int:
        """Return whether this exact attempt committed an outcome."""
        outcome = self._transition_attempt(job_id, state, expected_owner, expected_attempts,
                                           result=result, error=error)
        return int(outcome is not None)

    def _attempt_fence(self, owner, policy: str) -> str:
        """SQL shared by initial inspection, local task cancellation and final CAS."""
        fence = "id=? AND state='running' AND owner IS ? AND attempts=?"
        if policy in ("active", "shutdown"):
            if owner != self.owner_id:
                return fence + " AND 0"
            if policy == "active":
                fence += f" AND lease_expires_at > {_SQL_NOW}"
        elif policy in ("abandoned", "overdue"):
            abandoned = f"owner IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= {_SQL_NOW}"
            if policy == "overdue" and owner == self.owner_id:
                abandoned += " OR deadline_at <= strftime('%Y-%m-%dT%H:%M:%f+00:00','now','-30 seconds')"
            fence += f" AND ({abandoned})"
        else:
            raise ValueError(f"unknown attempt policy: {policy}")
        return fence

    def _transition_attempt(self, job_id, state, owner, attempt, *, result=None, error=None,
                            policy="active") -> str | None:
        """One writer snapshot for lease eligibility, cancellation, retry budget and outcome."""
        if attempt is None:
            return None  # An owner ID alone is not an execution token.
        if owner is _SELF:
            owner = self.owner_id
        fence = self._attempt_fence(owner, policy)
        token = (job_id, owner, attempt)
        with self.db.transaction() as conn:
            row = conn.execute(f"SELECT * FROM jobs WHERE {fence}", token).fetchone()
            if row is None:
                return None
            now = utcnow_iso()

            next_at = None
            if row["cancel_requested"]:
                state, error = "cancelled", self._json({"reason": "cancel requested"})
            elif state == "completed" and row["deadline_at"] and row["deadline_at"] <= now:
                state, error = "retry", self._json({"type": "TimeoutError",
                                                    "message": "job exceeded its timeout",
                                                    "attempts": attempt})
            if state == "retry":
                if attempt < row["max_attempts"]:
                    delay = min(self._backoff_base * (2 ** max(attempt - 1, 0)), self._backoff_max)
                    state, next_at = "queued", iso_in(delay)
                else:
                    state = "failed"
            if state == "completed":
                fence += f" AND (deadline_at IS NULL OR deadline_at > {_SQL_NOW})"
            cur = conn.execute(
                "UPDATE jobs SET state=?, result=?, error=?, finished_at=?, next_attempt_at=?, "
                f"deadline_at=NULL, owner=NULL, lease_expires_at=NULL WHERE {fence}",
                (state, result if state == "completed" else None, error,
                 None if next_at else now, next_at, *token))
            if cur.rowcount != 1:
                return None
            event = "retry-scheduled" if next_at else f"finished-{state}"
            detail = f"attempt {attempt}: {error or ''}"
            self._event(job_id, event, detail)
            if not next_at:
                audit(self.db, actor="system", action=f"job.{state}", detail={"job_id": job_id})
        self._notify()
        return state

    def _event(self, job_id: str, event: str, detail: str | None = None) -> None:
        try:
            self.db.execute(
                "INSERT INTO job_events(job_id, event, detail, created_at) VALUES(?,?,?,?)",
                (job_id, event, detail, utcnow_iso()),
            )
        except Exception as exc:  # visible degradation (SW-026)
            record_failure("job_event_write_failures", exc)

    def _notify(self) -> None:
        self._wakeup.set()

    # -- control -------------------------------------------------------------
    def request_cancel(self, job_id: str) -> tuple[bool, str]:
        """Atomic cancellation (SW-020): every decision is a guarded UPDATE, so
        a state change between inspection and write can neither clobber another
        worker's active execution nor report success that did not happen."""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return False, "not_found"
            previous = row["state"]
            if previous in ("queued", "pending-approval"):
                now = utcnow_iso()
                changed = conn.execute(
                    "UPDATE jobs SET state='cancelled', cancel_requested=1, approval_token=NULL, "
                    "error=?, finished_at=?, deadline_at=NULL, next_attempt_at=NULL WHERE id=? AND state=?",
                    (self._json({"reason": "cancelled before execution"}), now, job_id, previous))
                if changed.rowcount != 1:
                    return False, "unchanged"
                conn.execute("UPDATE approval_requests SET status='cancelled', decided_at=? "
                             "WHERE job_id=? AND status='waiting'", (now, job_id))
                outcome = "cancelled"
                self._event(job_id, "cancelled", f"cancelled while {previous}")
            elif previous == "running":
                changed = conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND state='running'",
                                       (job_id,))
                if changed.rowcount != 1:
                    return False, "unchanged"
                outcome = "cancelling"
                self._event(job_id, "cancel-requested", "cooperative cancellation signalled")
            else:
                return False, f"already {previous}"
            audit(self.db, actor="session (CSRF)", action="job.cancel",
                  detail={"job_id": job_id, "from": previous})
        self._notify()
        return True, outcome

    # -- approvals (SW-001) -----------------------------------------------------
    def _approval_pin_hash(self) -> str | None:
        return self.db.get_meta("approval_pin_hash")

    def approvals_enabled(self) -> bool:
        return bool(self._approval_pin_hash())

    def approve(self, job_id: str, pin: str) -> Any:
        return self._resolve_approval(job_id, pin, approve=True)

    def deny(self, job_id: str, pin: str) -> Any:
        return self._resolve_approval(job_id, pin, approve=False)

    def _resolve_approval(self, job_id: str, pin: str, *, approve: bool) -> Any:
        stored = self._approval_pin_hash()
        if not stored:
            # No human has ever configured a PIN: sensitive operations stay
            # disabled so an automated browser agent cannot self-approve.
            raise ApprovalError("approvals are disabled until an approval PIN is set by a human")
        if not verify_pin(pin, stored):
            audit(self.db, actor="reject", action="approval.rejected", detail={"job_id": job_id})
            raise ApprovalError("invalid approval PIN")
        decision = "approved" if approve else "denied"
        refusal = "approval.refused"
        try:
            with self.db.transaction() as conn:
                # PIN hashing stays outside the writer lock; rotation invalidates
                # the checked credential before *either* decision is committed.
                if self._approval_pin_hash() != stored:
                    raise ApprovalError("approval PIN changed during review; retry")
                row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None:
                    raise ApprovalError("unknown job")
                request = conn.execute("SELECT *, julianday(expires_at) > julianday('now') AS live "
                                       "FROM approval_requests WHERE job_id=?", (job_id,)).fetchone()
                if request is None:
                    raise ApprovalError("no approval request exists for this job")
                if not request["live"]:
                    raise ApprovalError("this approval request has expired; submit the operation again")
                if request["status"] != "waiting":
                    raise ApprovalError("this approval request has already been decided "
                                        "(approvals are single-use)")
                if row["state"] != "pending-approval":
                    raise ApprovalError("job is no longer pending approval")
                try:
                    payload = json.loads(row["payload"])
                    if not isinstance(payload, dict):
                        raise ValueError("not a JSON object")
                    fingerprint = compute_request_fingerprint(
                        row["kind"], payload, timeout_seconds=row["timeout_seconds"], source=row["source"])
                except (ValueError, TypeError, RecursionError, OverflowError):
                    raise ApprovalError("job payload or execution parameters are not valid; refused") from None
                if request["kind"] != row["kind"] or fingerprint != request["payload_hash"]:
                    refusal = "approval.tamper_refused"
                    raise ApprovalError("job payload no longer matches the approved request; refused")
                if approve:
                    changed = conn.execute(
                        "UPDATE jobs SET state='queued', approval_token=NULL, requires_approval=1 "
                        "WHERE id=? AND state='pending-approval'", (job_id,))
                else:
                    changed = conn.execute(
                        "UPDATE jobs SET state='cancelled', error=?, finished_at=?, approval_token=NULL, "
                        "deadline_at=NULL WHERE id=? AND state='pending-approval'",
                        (self._json({"reason": "denied by human operator"}), utcnow_iso(), job_id))
                if changed.rowcount != 1:
                    raise ApprovalError("job did not change; decision not recorded")
                # Time can advance while fingerprinting. Use the database clock
                # at the decision statement; failure rolls back the job update.
                cur = conn.execute(
                    f"UPDATE approval_requests SET status = '{decision}', decided_at = {_SQL_NOW} "
                    "WHERE id=? AND job_id=? AND kind=? AND status='waiting' AND payload_hash=? "
                    "AND julianday(expires_at) > julianday('now') "
                    "AND (SELECT value FROM meta WHERE key='approval_pin_hash')=? "
                    "AND EXISTS (SELECT 1 FROM jobs j WHERE j.id=approval_requests.job_id "
                    "AND j.state=? AND j.kind=? AND j.payload=? AND j.timeout_seconds IS ? AND j.source=?)",
                    (request["id"], job_id, row["kind"], fingerprint, stored,
                     "queued" if approve else "cancelled", row["kind"], row["payload"],
                     row["timeout_seconds"], row["source"]),
                )
                if cur.rowcount != 1:
                    raise ApprovalError("approval expired or changed during review; refused")
                self._event(job_id, decision, f"{decision} by human PIN (single-use decision)")
                audit(self.db, actor="human (PIN verified)",
                      action="approval.granted" if approve else "approval.denied",
                      detail={"job_id": job_id, "kind": row["kind"], "payload_hash": fingerprint[:16]})
        except ApprovalError:
            audit(self.db, actor="system", action=refusal, detail={"job_id": job_id})
            raise
        self._notify()
        return self.get(job_id)

    # -- serialization ---------------------------------------------------------
    @staticmethod
    def _json(value: Any) -> str:
        from samwise_companion.security import json_dumps

        return json_dumps(value)

    @staticmethod
    def to_dict(row) -> dict[str, Any]:
        """Public JSON shape of a job (never exposes approval_token)."""

        def as_json(raw: str | None) -> Any:
            if raw is None:
                return None
            try:
                import json as _json

                return _json.loads(raw)
            except ValueError:
                return raw

        return {
            "id": row["id"],
            "kind": row["kind"],
            "state": row["state"],
            "payload": as_json(row["payload"]),
            "result": as_json(row["result"]),
            "error": as_json(row["error"]),
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "timeout_seconds": row["timeout_seconds"],
            "requires_approval": bool(row["requires_approval"]),
            "source": row["source"],
            "idempotency_key": row["idempotency_key"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "cancel_requested": bool(row["cancel_requested"]),
            "owner": row["owner"],
        }

    def to_dict_with_approval(self, row) -> dict[str, Any]:
        """Job dict plus the bound approval-request facts (SW-001)."""
        data = self.to_dict(row)
        request = self.approval_request(row["id"])
        data["approval"] = None if request is None else {
            "status": request["status"],
            "created_at": request["created_at"],
            "expires_at": request["expires_at"],
            "decided_at": request["decided_at"],
        }
        return data
