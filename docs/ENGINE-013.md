# Execution and approval boundaries: introduced in 0.1.3, unchanged in 0.1.4

## Before evidence (collected before modifying the engine)

Source: `intake/samwise-companion-0.1.1` from the 0.1.2 archive. Initial `git diff --no-index` comparisons of `samwise_companion/jobs/engine.py` and `samwise_companion/db.py` against the working target were empty. Line references below are to the intake.

- **SW-066:** `_execute` passes a captured attempt to `_handle_failure`, but the retry `UPDATE` (engine 716–750) checks only running state and owner. `_finish` also permits calls without an attempt, including the unknown-kind branch.
- **SW-067:** `JobContext.checkpoint` (125–148) does not select `attempts`, permits non-running states other than `cancelled`, and accepts an own running row with a missing lease. Ownership loss and operator cancellation both become a cancelled result in `_execute` (692–695).
- **SW-068:** `recover` (445–499) excludes *this* owner from its live-lease check. The exhausted-budget branch doesn't recheck expiry before failing; on ownerless snapshots it even relaxes the owner guard. The nonexhausted branch has a stronger compare-and-set. `_reclaim_overdue` (598–619) cancels by job ID alone and records a reclaim before proving a write occurred.
- **SW-069:** `_sweeper_loop` (565–579) floors its interval at one second, then extends every running row for this owner, even expired, stale or untracked attempts. `config.py:113–115` likewise reports one second for a supported one-second lease. Inflight registration/cleanup (557–559) is keyed by job alone.
- **SW-070:** `_finish` (765–779) clears an accepted cancellation on success. A cancellation after a task's last checkpoint can thus yield a completed result. `_handle_failure` ignores cancellation on timeout. `request_cancel` uses two independent statements and parks a pending job without closing its waiting approval (799–827).
- **SW-071:** `_resolve_approval` (843–921) reads the PIN hash, job, request, expiry and payload fingerprint before either decision transaction. Only state and waiting status are rechecked. The HTML caller `web/pages.py:226–231` delegates both outcomes to this function. The sweeper reads expiry and orphan candidates before its own updates (621–666).
- **Migration:** `db.py:222–251` applies migration DDL in autocommit mode; `executescript` is not an implicit all-or-nothing transaction. Version checks and secret creation span separate writes. A failed upgrade can leave a partly updated schema; concurrent initializers can replace a just-created secret.
- **Legacy idempotency:** Intake engine 295–316 accepts an existing key if parsing the old row for backfill fails (fingerprint becomes `None`). Its concurrent insert fallback at 348–359 also treats a missing fingerprint as a match, even though no match has been established.
- **Legacy exhausted queue:** `release_owned_leases` (425–443) unconditionally requeues on graceful stop; `_claim_next` (503–532) does not check the remaining budget before incrementing attempts.

Controls retained: bound SQL parameters, atomic `BEGIN IMMEDIATE` claim and approval writes, durable cancellation intent across recovery, and retry budget/backoff. A SQLite fence controls persistent job outcomes, not external side effects that have already started. Qualification uses disposable local state only.

## What changed and what was checked

- **066–068:** Worker outcomes require a running row, exact owner/attempt and a live lease. Lost checkpoints stop the executor without writing an outcome. Recovery uses a distinct abandonment predicate, including exact NULL ownership, and checks it again at the write. Own overdue tasks are cancelled by `(job, attempt)` and drained before this sweeper publishes a retry. Tests cover same-owner reassignment, missing lease, non-running states, exhaustion and a second OS process renewing/taking ownership after the recovery scan.
- **069:** Heartbeats at one-third of the actual lease renew only live, tracked attempts that have not finished. A one-second lease test holds an executor open while an independent process performs recovery; it must report one running row untouched and zero requeues. A separate single-tick test proves an untracked expired row is not resurrected. `config.py`'s interval property has also been aligned by its owner.
- **070:** Cancellation accepted before completion or timeout wins the final writer transaction; the result stays NULL and no retry is scheduled. Cancellation of a queued/pending job and closure of any waiting review (`status='cancelled'`) commit together. Once an outcome wins first, cancellation reports the terminal state instead. Exhausted shutdown/legacy queued rows cannot spend another attempt.
- **071:** A credential is verified outside the writer lock for cost, then its stored hash is rechecked inside. Approve and deny use the same locked job/request snapshot, current canonical fingerprint and status checks. The final decision statement checks database time, credential identity, and the bound job fields; a missed guard rolls back both writes. Tests inject changes immediately before lock acquisition and *between the two writes* and check the persisted pair. An expired request refused by the decision path can remain waiting until the sweeper parks it. `web/pages.py` delegates both actions without separately authorizing or recording a successful decision; no caller signature change is required.
- **Persistence:** Schema version remains 2. First initialization, additive v1 migration, full DDL, metadata and secret creation execute under a single immediate transaction. A fault after the additive DDL leaves `sqlite_master`, the v1 version and existing data intact; a subsequent clean reopen migrates the row. Idempotency lookup/backfill now shares the submission transaction, refuses malformed legacy payloads, and handles provably equivalent legacy defaults.
- **Other callers:** Existing builtin executors in `jobs/tasks.py` already checkpoint. The registered Ollama executor also checkpoints immediately before its provider call and after the response. No task implementation or provider call was needed for this work. Intake's HTTP lifespan invokes `recover()` explicitly and again through `start()`; the predicate fixes make a second pass safe, but the web owner can remove the redundant explicit call to avoid double startup work/audit.

## Reproduce

Windows host, audit `.venv`: Python 3.14.6, SQLite 3.50.4, pytest 9.0.2. The original-suite `logs/baseline.json` existed before production edits. Its platform/dependency failures are **not** counted as execution-finding evidence.

From `samwise-audit`, run the target test module against the intake package without installing, copying tests into, or writing bytecode/cache into intake:

```powershell
.\.venv\Scripts\python.exe -B -c "import sys; sys.path.insert(0,'intake/samwise-companion-0.1.1'); import samwise_companion,pytest; print(samwise_companion.__file__); sys.exit(pytest.main(['--noconftest','-p','no:cacheprovider','--import-mode=importlib','--tb=no','--basetemp=logs/engine-before-tmp','samwise-companion-0.1.3/tests/test_execution_v013.py']))"
```

Result: intake package path printed; **29 failed in 2.39s**, exit 1 as expected. The first 19 cases had also been run against intake *before* production edits. These tests are state invariants on private SQLite fixtures, not endpoint probes.

From `samwise-audit/samwise-companion-0.1.3`:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$py = '..\.venv\Scripts\python.exe'
& $py -B -m pytest -p no:cacheprovider --basetemp=../logs/engine-after-tmp --tb=short tests/test_execution_v013.py tests/test_native_queue.py tests/test_sw003_leases.py
& $py -B -m pytest -p no:cacheprovider --basetemp=../logs/engine-contract-tmp --tb=short tests/test_jobs_engine.py tests/test_recovery.py tests/test_sw004_to_sw017.py tests/test_sw001_approvals.py -k 'not database_file_permissions_restrictive'
& $py -B -m pytest -p no:cacheprovider --basetemp=../logs/engine-issue-tmp --tb=short tests/test_sw017_to_sw061.py -k 'stale_finish or stale_failure or own_failure or cancel_is_atomic or checkpoint_detects or checkpoint_allows or recovery_stats or approval_release_is_transactional or approval_recalculates or no_orphaned_pending or execute_never_commits or execute_commits or timeout_is_part or source_is_part'
& $py -B -m pyflakes samwise_companion/jobs/engine.py samwise_companion/db.py tests/test_execution_v013.py
```

Results: **35 passed** (29 new plus 6 process/SQLite controls), **48 passed / 1 deselected**, **16 passed / 39 deselected**; pyflakes exited 0. The second command excludes the unrelated filesystem-permission case, not an engine assertion. The third is a focused selection of pre-existing historical checks. These are not a full-suite or other-platform attestation. Disposable jobs and synthetic review data only; no external service or real credential was used. Lease timestamps assume a shared host clock and SQLite-compatible local locking. Neither a database fence nor cooperative cancellation can undo an external effect that has already occurred.
