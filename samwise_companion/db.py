"""SQLite persistence layer (WAL mode).

One process, one writer connection guarded by an RLock. WAL mode gives
concurrent readers during writes; ``PRAGMA synchronous=NORMAL`` keeps the
durable-queue guarantees reasonable without excessive fsyncs. All timestamps
are UTC ISO-8601 strings so they sort lexicographically.

Schema versions:
* **1** — v0.1.0 layout.
* **2** — v0.1.1 (SW-003/004/001): ``jobs.owner`` + ``jobs.lease_expires_at``
  (worker lease semantics), ``jobs.payload_fingerprint`` (idempotency binding),
  new ``approval_requests`` table (bound, expiring, single-use approvals).

Databases created by v0.1.0 are migrated in place on first open of v0.1.1;
column additions use ``ALTER TABLE`` defaults so v1 rows remain valid
(worker/lease columns are NULL = "no live lease"). A database written by a
*newer* schema is refused rather than silently mishandled.

Transactions: :meth:`Database.transaction` takes an immediate write lock and
refuses to nest silently (SW-014) — nested use raises :class:`NestedTransaction`,
because a nested ``BEGIN`` would either fail or break the outer transaction's
atomicity.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import stat
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    kind         TEXT NOT NULL DEFAULT 'browser',
    label        TEXT,
    csrf_token   TEXT NOT NULL,
    visits       INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel    TEXT NOT NULL DEFAULT 'general',
    content    TEXT NOT NULL,
    source     TEXT NOT NULL,
    session_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS counters (
    name       TEXT PRIMARY KEY,
    value      INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS challenges (
    id        TEXT PRIMARY KEY,
    nonce     TEXT NOT NULL,
    response  TEXT,
    status    TEXT NOT NULL DEFAULT 'issued',
    issued_at TEXT NOT NULL,
    solved_at TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,
    kind             TEXT NOT NULL,
    payload          TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'queued',
    priority         INTEGER NOT NULL DEFAULT 5,
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 3,
    timeout_seconds  REAL,
    idempotency_key  TEXT UNIQUE,
    payload_fingerprint TEXT,
    result           TEXT,
    error            TEXT,
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    deadline_at      TEXT,
    next_attempt_at  TEXT,
    heartbeat_at     TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    requires_approval INTEGER NOT NULL DEFAULT 0,
    approval_token   TEXT,
    owner            TEXT,
    lease_expires_at TEXT,
    source           TEXT NOT NULL DEFAULT 'api',
    session_id       TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, priority, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_kind  ON jobs(kind);
CREATE INDEX IF NOT EXISTS idx_jobs_owner ON jobs(owner, state);

CREATE TABLE IF NOT EXISTS approval_requests (
    id           TEXT PRIMARY KEY,
    job_id       TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'waiting',
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    decided_at   TEXT
);

CREATE TABLE IF NOT EXISTS job_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT NOT NULL,
    event      TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_job_events_job ON job_events(job_id);

CREATE TABLE IF NOT EXISTS playback_operations (
    job_id           TEXT PRIMARY KEY,
    state            TEXT NOT NULL,
    owner_token      TEXT,
    lease_expires_at TEXT,
    stop_requested   INTEGER NOT NULL DEFAULT 0,
    started_at       TEXT,
    finished_at      TEXT,
    detail           TEXT
);
CREATE INDEX IF NOT EXISTS idx_playback_active
    ON playback_operations(state, lease_expires_at);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor      TEXT NOT NULL DEFAULT 'unknown',
    action     TEXT NOT NULL,
    path       TEXT,
    status     INTEGER,
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at);

CREATE TABLE IF NOT EXISTS lab_evidence (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,
    origin      TEXT,
    user_agent  TEXT,
    session_id  TEXT,
    status      INTEGER,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_evidence_created ON lab_evidence(created_at);
"""

#: Statements that upgrade a v1 database to v2 in place (idempotent-safe).
V2_MIGRATION = [
    "ALTER TABLE jobs ADD COLUMN payload_fingerprint TEXT",
    "ALTER TABLE jobs ADD COLUMN owner TEXT",
    "ALTER TABLE jobs ADD COLUMN lease_expires_at TEXT",
    """CREATE TABLE IF NOT EXISTS approval_requests (
           id           TEXT PRIMARY KEY,
           job_id       TEXT NOT NULL UNIQUE,
           kind         TEXT NOT NULL,
           payload_hash TEXT NOT NULL,
           status       TEXT NOT NULL DEFAULT 'waiting',
           created_at   TEXT NOT NULL,
           expires_at   TEXT NOT NULL,
           decided_at   TEXT
       )""",
]


class NestedTransaction(RuntimeError):
    """Raised when ``transaction()`` is used inside another transaction."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow_iso() -> str:
    """UTC timestamp with millisecond precision (lexicographically sortable)."""
    return utcnow().isoformat(timespec="milliseconds")


def iso_in(seconds: float) -> str:
    return (utcnow() + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


class Database:
    """Thread-safe single-connection SQLite wrapper (one process per database)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0)
        # SW-035 transaction contract: the driver runs in explicit-autocommit
        # mode (isolation_level=None). Ordinary statements commit immediately;
        # transactions exist ONLY inside Database.transaction() (BEGIN IMMEDIATE
        # ... commit/rollback). execute() never commits someone else's
        # transaction, and sqlite3's implicit per-statement BEGINs are gone.
        self._conn.isolation_level = None
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=10000")
        # Restrictive permissions on the database and its WAL sidecars.
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists():
                try:
                    os.chmod(candidate, stat.S_IRUSR | stat.S_IWUSR)  # 0600
                except OSError:
                    pass
        try:
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    # -- schema ---------------------------------------------------------
    def _migrate(self) -> None:
        # Serialize first opens across processes as well as threads. SQLite DDL
        # is transactional, but executescript() implicitly ends a pending
        # transaction in legacy driver mode: execute each complete DDL statement.
        with self.transaction() as conn:
            # Bootstrap just the meta table so the stored version is readable,
            # then upgrade an existing v1 database BEFORE applying the full
            # v2 schema (its indexes reference the new columns).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            stored = self.get_meta("schema_version")
            if stored is not None and int(stored) > SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema {stored} is newer than supported {SCHEMA_VERSION}"
                )
            if stored == "1":
                # In-place v1 -> v2 upgrade (v0.1.0 database opened by v0.1.1).
                # CREATE IF NOT EXISTS does not extend the existing jobs table,
                # so the missing columns/tables are added explicitly.
                for statement in V2_MIGRATION:
                    try:
                        conn.execute(statement)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise
            statement = ""
            for line in SCHEMA.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                raise RuntimeError("incomplete schema statement")
            self.set_meta("schema_version", str(SCHEMA_VERSION))
            if self.get_meta("server_secret") is None:
                # Per-install secret used to derive challenge responses.
                self.set_meta("server_secret", secrets.token_hex(32))

    # -- primitives -----------------------------------------------------
    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        """Run a statement. Commits ONLY when no explicit transaction is open
        (SW-035): inside :meth:`transaction` the caller owns commit/rollback, so
        an ordinary execute() never commits the surrounding transaction."""
        with self._lock:
            cur = self._conn.execute(sql, params)
            if not self._conn.in_transaction:
                self._conn.commit()
            return cur

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Write transaction with an immediate write lock (atomic claims).

        Nesting is refused loudly (SW-014): a nested ``BEGIN`` on the shared
        connection would silently break the outer transaction's atomicity.
        """
        with self._lock:
            if self._conn.in_transaction:
                raise NestedTransaction(
                    "transaction() called inside another transaction; nested use "
                    "would silently break atomicity (SW-014)"
                )
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def query_all(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple | list = ()) -> Any:
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    # -- helpers --------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._conn.commit()
            finally:
                self._closed = True
                self._conn.close()

    # -- domain counts ---------------------------------------------------
    def job_state_counts(self) -> dict[str, int]:
        rows = self.query_all("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state")
        return {row["state"]: int(row["n"]) for row in rows}

    def table_count(self, table: str) -> int:
        assert table in {"messages", "challenges", "lab_evidence", "audit_log",
                         "sessions", "jobs", "approval_requests"}
        return int(self.scalar(f"SELECT COUNT(*) FROM {table}") or 0)
