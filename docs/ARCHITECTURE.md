# Architecture — Samwise Companion by Kayock 0.2.0

Kayock speech uses the existing persistent job engine. Synthesis produces a
validated WAV in the private data directory. SQLite `playback_operations`
coordinates one native Windows speaker owner across worker processes and binds
recovery state to the logical job id. A started operation left by a crash is
reported `uncertain` and never replayed automatically; exactly-once audibility
is not claimed.

Platform and evidence scope: Windows is primary, Ubuntu secondary. POSIX modes refer only to Ubuntu; Windows uses filesystem ACLs. Actual attended Dot speech acceptance is recorded in `RELEASE-0.2.0.md`; real Ollama inference and unattended conversational operation were not qualified.

## 1. Position in the pair

```
┌─────────────────────────────┐          ┌──────────────────────────────────────┐
│ Samwise (cloud reasoning)   │          │ Authorized local machine             │
│  • plans, reasons, converses│  browser │  ┌────────────────────────────────┐  │
│  • drives the authorized    │─────────►│  │ Samwise Companion (FastAPI)    │  │
│    browser                  │  only    │  │ 127.0.0.1:8787 (localhost only)│  │
└─────────────────────────────┘          │  │  • Integration Laboratory      │  │
                                         │  │  • Job engine (SQLite WAL)     │  │
                                         │  │  • Adapters (Ollama, …)        │  │
                                         │  └───────────────┬────────────────┘  │
                                         │                  │ loopback          │
                                         │          ┌───────▼───────┐           │
                                         │          │ Ollama :11434 │ (optional)│
                                         │          └───────────────┘           │
                                         └──────────────────────────────────────┘
```

Samwise never gets shell, filesystem or network access to the machine. It gets one
thing: an HTTP surface on loopback whose every operation is allowlisted, CSRF-checked
and audited. The Dot's *only* transport is the browser it is already authorized to
use; direct terminal networking is blocked in the field and is not relied upon.

## 2. Components

| Module | Responsibility |
| --- | --- |
| `samwise_companion/version.py` | single source of truth for identity/versions |
| `samwise_companion/config.py` | one authoritative resolver (args > `SAMWISE_*` env > `settings.json` in resolved data dir > defaults), full numeric/cross-field validation (SW-006/008), 0700 data dir |
| `samwise_companion/db.py` | one transaction contract: explicit-autocommit driver, transactions only inside `transaction()` (SW-035); nested use raises | SQLite (WAL) wrapper: one writer connection + RLock, `BEGIN IMMEDIATE` transactions, idempotent migrations, per-install server secret |
| `samwise_companion/security.py` | sessions (HttpOnly, SameSite=Strict, sliding TTL), CSRF tokens, strict Host/Origin validation, PBKDF2 approval PIN, audit + evidence writers, challenge derivation (HMAC) |
| `samwise_companion/jobs/engine.py` | durable job engine: submit/claim/execute/retry/cancel/timeout/recover/approve |
| `samwise_companion/jobs/tasks.py` | deterministic task specs (`echo`, `transform`, `delay`, `diagnostic_fail`) with strict payload validation |
| `samwise_companion/adapters/base.py` | `ApplicationAdapter` ABC + `AdapterRegistry` (extensible to Kayock Voice, memory, knowledge, projects, MCP) |
| `samwise_companion/adapters/ollama.py` | optional Ollama adapter: read-only health/model discovery, approved inference job spec |
| `samwise_companion/capabilities.py` | machine-readable capability directory (the contract) |
| `samwise_companion/web/app.py` | FastAPI assembly: security middleware, lifespan, exception handlers |
| `samwise_companion/web/deps.py` | session/CSRF helpers, page rendering, evidence recording |
| `samwise_companion/web/api.py` | JSON API (`/api/*`) |
| `samwise_companion/web/pages.py` | dashboard pages + approvals/settings POST actions |
| `samwise_companion/web/lab.py` | Integration Laboratory form endpoints + audio + session + evidence pages |
| `samwise_companion/web/templates/` | Jinja2 server-rendered pages (semantic HTML, no-JS core workflow) |
| `samwise_companion/web/static/` | one CSS file, one vanilla-JS file, bundled WAV tone |

## 3. Data model (SQLite, WAL)

Schema **v2** (v0.1.1) migrates v1 databases in place on first open: `jobs.owner`,
`jobs.lease_expires_at`, `jobs.payload_fingerprint`, and the `approval_requests`
table (SW-001/003/004). All additions are nullable/additive — v0.1.0 rows stay valid.

- **jobs** — `id` (uuid), `kind`, JSON `payload`, `state`, `attempts/max_attempts`,
  `timeout_seconds`, unique `idempotency_key`, JSON `result`, JSON `error`,
  lifecycle timestamps (`created/started/finished/deadline/next_attempt/heartbeat`),
  `cancel_requested`, `requires_approval`, `source`, `session_id`.
- **job_events** — append-only per-job history (`created`, `claimed`,
  `retry-scheduled`, `cancel-requested`, `approved`, `denied`, `finished-*`,
  `requeued-after-restart`).
- **sessions** — id, CSRF token, visit counter, sliding expiry (session-persistence
  experiment + CSRF anchor).
- **messages**, **counters**, **challenges** — persistent lab state.
- **lab_evidence** — timestamped communication records (kind, method, path, origin,
  user agent, session, status, detail).
- **audit_log** — durable security trail (actor, action, path, status, detail);
  includes rejected requests.
- **meta** — schema version, per-install `server_secret`, approval PIN hash, adapter
  policy flags.

All timestamps are UTC ISO-8601 with millisecond precision (lexicographically
sortable). WAL mode allows readers during writes; file permissions are 0600, data dir
0700.

## 4. Request flow (unsafe request)

```
browser POST ─► LocalSecurityMiddleware
                 1 Host must be 127.0.0.1/localhost(:port)      → else 403 + audit
                 2 Content-Length ≤ max_body_bytes (256 KiB)    → else 413 + audit
                 3 Origin (if present) must equal app origin;   → else 403 + audit
                   Sec-Fetch-Site must not be cross-site
               ► route handler
                 4 session cookie → server-side session row     → else 403
                 5 CSRF token (form field or X-CSRF-Token header) must match session
                 6 input schema validation (strict, per capability)
                 7 explicit allowlist check (task kind enabled? adapter on?)
               ► action (DB write / job submit / adapter probe)
                 8 audit record (accepted) + lab_evidence record (lab endpoints)
```

Read-only GETs skip steps 4–5 by design (they mutate nothing) but still pass the
middleware gate.

## 5. Job engine mechanics

Worker writes require the exact running attempt and owner, not just a job ID.
Completion, retry, cancellation, recovery and shutdown use different eligibility
rules; see `ENGINE-013.md` for the write-time predicates. A live lease cannot
be reclaimed merely because a different process started. Approval and denial
use a single locked snapshot; validity and expiry are checked again at the decision write.

- **Submission** — kind must be in the `TaskRegistry` allowlist; payload validated by
  the spec; `requires_approval` specs park the job in `pending-approval` and create a
  bound, expiring approval request (SW-001). A UNIQUE `idempotency_key` is bound to the
  canonical fingerprint of kind, normalized payload, effective timeout and source surface: identical retries return the
  original job; a different payload is an explicit 409 `idempotency_conflict` (SW-004),
  including under concurrent races.
- **Worker ownership & leases (SW-003)** — every claim stamps `owner` (unique
  per-process id) and `lease_expires_at` inside the atomic claim transaction. The
  sweeper renews leases every lease/3; recovery touches `running` rows only when the
  lease has expired (or is absent, i.e. v0.1.0 rows), so a second process never steals
  live work. Graceful shutdown releases owned leases immediately; the sweeper reclaims
  abandoned leases only after awaiting any local inflight task for that id (no
  duplicate execution in-process). Multi-process qualification: 3 concurrent worker
  processes on one database, zero duplicate claims (`tests/test_sw003_leases.py`).
  Execution is capped by `max_concurrent_jobs` (SW-012). A hard-killed worker's job
  resumes after the lease expires — deliberate safety/latency trade-off; leases are
  trust-cooperative (single-operator machine assumption).
- **Atomic claim** — `BEGIN IMMEDIATE`; select one `queued` row
  (`priority, created_at` order); `UPDATE … WHERE id=? AND state='queued'`; the
  winner's `rowcount` is 1. Attempts increment and a persisted `deadline_at` is set.
- **Execution** — asyncio task per job; executor receives a `JobContext` whose
  `checkpoint()` polls `cancel_requested`/`deadline` in the DB (durable, cross-thread
  safe). Wrapped in `asyncio.wait_for(timeout)`.
- **Failure path** — `attempts < max_attempts` → re-queued with exponential backoff
  (capped) and a `retry-scheduled` event; otherwise `failed` with
  `{type, message, attempts}`. Timeouts follow the same bounded-retry path.
- **Cancellation (SW-005)** — queued/pending jobs finish `cancelled` immediately; running jobs
  get `cancel_requested=1` and executors stop at the next checkpoint. The intent is
  durable: a cancellation that wins the writer transaction prevents a later
  success or retry from discarding it.
- **Restart recovery** — on startup, an abandoned `running` row is re-queued
  if retry budget remains, else `failed` as `RestartInterrupted`. `queued` work
  resumes; `pending-approval` waits on. A sweeper loop heartbeats, fails
  long-overdue rows and purges expired sessions.
- **Approvals (SW-001)** — `pending-approval` jobs are released only by `engine.approve()`
  with the human PIN (PBKDF2-hashed in `meta`), against an unexpired `waiting` request
  bound to the job's payload hash; decisions are single-use. No PIN configured →
  approvals raise `ApprovalError` and the UI hides the approve form. Bootstrap of the
  PIN itself requires the out-of-band setup token (private file
  `<data dir>/setup-token.txt`, consumed on use) — a browser has no endpoint to
  create approval credentials, and adapter *enabling* requires the PIN.

## 6. Adapter interface

```python
class ApplicationAdapter(ABC):
    name, title, description
    capabilities() -> list[dict]        # contributions to the directory
    async check_health() -> AdapterStatus   # read-only, bounded, never raises
    async shutdown()
```

Adapters register optional `TaskSpec`s in the engine registry. A spec may declare
`requires_approval=True` and an `enabled_fn` — both are enforced at submission *and*
re-checked at execution time. The Ollama adapter validates the requested model against
actual model discovery before running, and never calls `/api/pull`. Future adapters
(Kayock Voice, external memory, knowledge management, project tracking, MCP) plug in
by subclassing and registering; none are implemented in this release.

## 7. Frontend

Server-rendered Jinja2 templates; one CSS file (dark theme, emerald accents, subtle
fantasy serif + gold ornaments; responsive via `clamp()`/grid; scrollable tables;
prefers-reduced-motion respected) and one small vanilla JS file. JavaScript is a
progressive enhancement only: the JSON POST experiment and live job polling. The core
workflow — navigate, read, submit forms, follow redirects, retrieve results — works
with JS disabled (meta-refresh on active job pages). Every page carries
`<meta name="csrf-token">` for agents. No CDN, no fonts, no frameworks, no fake
statistics: every number on the Overview is a live SQL count.

## 8. Testing strategy

87 pytest tests drive the real app through `TestClient` (lifespan included), plus
`httpx.MockTransport` for Ollama flows and raw SQLite seeding for crash recovery.
Coverage areas map 1:1 to the qualification requirements (see
`docs/ACCEPTANCE.md`). Browser-level qualification uses a headless Chromium agent
against a live uvicorn process; it is recorded in `docs/ACCEPTANCE.md` and is
distinct from real-Dot qualification, which only the actual Samwise Dot can perform.
