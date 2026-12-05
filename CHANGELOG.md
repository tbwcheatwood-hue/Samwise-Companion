# Changelog — Samwise Companion by Kayock

## v0.1.4 — release portability correction (2026-12-04)

Single-purpose correction to the v0.1.3 packaging. No application, job-engine, authorization, schema or deployment-architecture code changed; the only runtime-package edit is the version constant.

- **SW-074:** the packaged `install.sh` and `uninstall.sh` carried Windows CRLF line endings, so Linux Bash rejected `set -euo pipefail` (`set: pipefail: invalid option name`) and three installation tests failed on Linux. Both scripts are LF. Native Windows PowerShell launchers are unchanged.
- `.gitattributes` now fixes the convention per file type: LF for shell scripts, the systemd unit, the manifest and itself; CRLF for PowerShell; every other path is never converted, because the manifest hashes exact bytes.
- `tools/verify_release.py` (run from the extracted root) now rejects any carriage return in a `.sh`/`.bash` file or a file with a shell shebang, even when its checksum is listed correctly in the manifest. A hash proves identity, not that the file is usable.
- New release-layout tests cover the shipped scripts, the rule file, the service unit and PowerShell launchers, a correctly checksummed CRLF script, and non-shell files that legitimately contain CR bytes.
- New `test_sw074_bash_entrypoints_parse_and_execute` runs `bash -n` and the real launchers' `--version` and not-installed paths whenever a Bash is available (Git Bash on Windows, system Bash on Linux).
- Installation rejection tests now assert the exit status **and** the intended `samwise-companion: <reason>` message. A shell parse error, missing interpreter or an earlier unrelated refusal can no longer satisfy a test that claims to prove a particular safeguard.
- Version 0.1.4 on every executable and displayed surface (`version.py` is the single source). Data directories and markers from v0.1.3 remain valid; install a new release into a new directory as before.

See `docs/RELEASE-0.1.4.md` and `docs/qualification/` for evidence; v0.1.3 evidence is preserved unchanged under `docs/qualification/v0.1.3/`.

## v0.1.3 — independent Windows-first corrective cycle

The supplied ZIP matched its recorded SHA-256 but its manifest was in a different directory from all 165 listed files. This release places the source, qualification evidence and verifier under one root. It targets native Windows first and retains Ubuntu launch support. See `docs/CORRECTIVE_REPORT.md` for current results and release blockers; the sections below are historical developer records, not independent evidence for 0.1.3.

## v0.1.2 — comprehensive corrective release (2026-12-04)

Second corrective release: 44 audit findings (43 active after SW-030 was
withdrawn) independently verified against the untouched v0.1.1 tree, then
repaired. Architecture, functionality, security boundaries and all previous
release evidence preserved; the v0.1.1 suite re-ran green (161) before any
change. Full per-finding detail: `docs/CORRECTIVE_REPORT.md`; raw evidence:
`docs/evidence/`.

### Worker ownership and execution reliability
- **SW-017/SW-018:** all job-state transitions are now fenced by owner and
  attempt number (safe-by-default); stale workers can neither overwrite
  completed results nor requeue another worker's active job.
- **SW-020:** cancellation is atomic (guarded UPDATEs only) and honest —
  no stale read can clobber an execution or claim success that never happened.
- **SW-021:** execution checkpoints verify lease ownership; a worker whose
  lease was lost or expired stops at the next checkpoint.
- **SW-028:** recovery statistics come from UPDATE rowcounts, never reads.

### Database and approval integrity
- **SW-035:** one transaction contract — `Database.execute()` commits only
  outside explicit transactions (`isolation_level=None`); nested use raises
  (SW-014 kept). Ordinary execute() can no longer defeat a rollback.
- **SW-019:** approval release/denial/expiry are single transactions.
- **SW-022:** approvals re-fingerprint the CURRENT payload (stored-column
  tampering no longer bypasses the binding).
- **SW-027:** job + approval request are created atomically; the sweeper parks
  orphaned pending jobs.

### Administrative authorization
- **SW-039/SW-040:** evidence erasure and session revocation require the human
  approval PIN; while no PIN exists they are disabled (fail closed).
- **SW-043:** audit actors state exactly what was verified: `human (PIN
  verified)`, `human (setup token verified)`, `session (CSRF)`, `reject`.

### Idempotency
- **SW-029:** fingerprints bind kind, normalized payload, effective timeout and
  submitting surface; identical retries deduplicate, anything else is 409.
- **SW-053:** the HTML path answers idempotency conflicts with 409 (was 500).

### Ollama adapter
- **SW-023:** generation options are allowlisted and hard-bounded.
- **SW-036/SW-037/SW-052:** health, model-discovery and inference responses are
  strictly validated; malformed provider answers are controlled failures.
- **SW-038:** a disabled adapter advertises no capabilities.

### Communication laboratory
- **SW-031:** solved challenges reject incorrect nonces; replays must prove the
  nonce. **SW-034:** the solve decision is one guarded transaction.
- **SW-056/SW-057:** job payloads preserve whitespace exactly and reject
  unknown fields. **SW-059/SW-060/SW-061:** JSON messages exact, oversized form
  input rejected (never truncated), chars vs UTF-8 bytes reported correctly.

### Configuration and installation
- **SW-033/SW-047/SW-048:** fractional ints, non-object settings.json and
  unknown booleans are explicit errors. **SW-046/SW-051:** data-dir init
  refuses symlinks, verifies ownership, writes a marker file.
- **SW-042/SW-045:** uninstall validates purge requests FIRST and requires the
  application marker. **SW-050:** unit generation is substitution-safe
  (verified with a real install at `dir with space & special`).

### Diagnostic integrity
- **SW-024/SW-026/SW-044:** evidence, job-event and audit write failures are
  counted, logged and visible on `/api/health` → `diagnostics`.
- **SW-025:** GET side effects documented and session-preserving (read-only
  evidence lookups). **SW-032:** NaN/Infinity rejected at every JSON surface.
- **SW-041:** malformed Origin headers are 403 (was 500).

### Qualification defects (test methodology)
- **SW-049:** portable wheelhouse (env var → fallback → explicit SKIP).
- **SW-054:** the multiprocess test now launches workers CONCURRENTLY (Popen).
- **SW-055:** `--strict-markers` + registered markers (collection exit 0).
- **SW-058:** graceful-shutdown test runs with active jobs (lease release
  provable). Suite: **218 tests**, green in normal/reverse/randomized order;
  pip-audit clean; real Chromium + no-JS qualification re-run.


## v0.1.1 — corrective release (2026-12-04)

Corrective release against the independent review of v0.1.0. No architectural
changes, no new features beyond the repairs; all original functionality and the
original regression suite are preserved (87 baseline tests re-run green before any
change; contracts were updated only where a finding mandates a behavior change).

### High

- **SW-001 — Human authorization independence.** The browsing agent could create
  the approval PIN and enable adapters itself (reproduced: 303/303/self-approval).
  Now: first PIN creation requires an out-of-band **setup token** (written to
  `<data dir>/setup-token.txt`, 0600, printed to the operator terminal; never
  served over HTTP; consumed on use). Enabling a privilege-granting adapter
  requires the human approval PIN. Approvals are **bound** to a specific job and
  its canonical payload hash, **expire** (configurable TTL, default 15 min), and
  are **single-use**; expiry parks the job as `cancelled`. Schema v2 adds
  `approval_requests`.
- **SW-002 — Unsafe uninstall directory handling.** `uninstall.sh --purge-data`
  would recursively delete any configurable path (reproduced: a fake `$HOME` was
  fully purged). Now: canonical-path resolution, symlink refusal, system/root/
  home/release-ancestor rejection, ownership check (uid must match), and typed
  confirmation (`SAMWISE_CONFIRM_PURGE` for non-interactive runs). Default
  remains data-preserving. Verified in isolated environments.
- **SW-003 — Job recovery and worker ownership.** Recovery reclaimed jobs that
  another process was actively executing (reproduced). Now: per-process worker
  ownership with **leases** (`owner`, `lease_expires_at`; heartbeat = lease/3).
  Recovery touches `running` rows only when their lease has expired (or is
  absent, e.g. v0.1.0 rows); graceful shutdown releases owned leases
  immediately; the sweeper reclaims abandoned leases after awaiting any inflight
  task (no in-process duplicates). Schema v2 adds the lease columns. Qualified
  with real multi-PROCESS tests (3 concurrent worker processes on one database,
  zero duplicate claims).

### Medium

- **SW-004 — Idempotency payload validation.** Key reuse with a different payload
  silently returned the original job (reproduced). Now every submission stores a
  canonical fingerprint of (kind, normalized payload); identical retries return
  the original job, different payloads get an explicit **409 `idempotency_conflict`**.
  v1-era rows are fingerprinted lazily for compatibility.
- **SW-005 — Cancellation lost during recovery.** Restart recovery cleared
  `cancel_requested` when requeuing (reproduced). Now cancellation intent is
  preserved across retries, requeues, crashes and recovery; the claim no longer
  resets it; `completed` is the only state that clears it.
- **SW-006 — Configuration discovery.** `settings.json` was silently ignored
  unless `SAMWISE_DATA_DIR` was set, and the default data dir was frozen at
  import time (both reproduced). Now one authoritative resolver
  (`resolve_data_dir` + `load_settings`): explicit args > `SAMWISE_*` env >
  `settings.json` in the resolved data dir > defaults, with identical behavior
  for direct launch, `run.sh` and systemd. Covered by tests (incl. env-HOME
  resolution).
- **SW-007 — Dependency reproducibility.** Minimum-version ranges despite "pinned"
  claims (reproduced). Now: exact full-closure pins in `requirements.txt`
  (runtime) and `requirements-dev.txt` (dev only), **upgraded to clear known
  CVEs** (starlette 1.10.0, fastapi 0.165.1, anyio 4.14.2, certifi 2026.10.18,
  idna 3.15, python-multipart 0.0.34 — pip-audit 2.10.1: *no known
  vulnerabilities*). python-multipart is a new runtime requirement (starlette 1.x
  needs it for all form parsing). Offline reproducibility via vendored wheelhouse
  (`SAMWISE_WHEELHOUSE`), verified by a fresh-venv install + full suite.
- **SW-008 — Configuration validation.** Zero/negative/non-finite/contradictory
  settings were accepted silently (reproduced ×6). Now every numeric field is
  validated before workers start (bounds, finiteness, cross-field relationships
  such as backoff max ≥ base, timeout max ≥ min, lease ≥ 4×poll) with actionable
  error messages naming field, constraint and value.
- **SW-009 — Systemd installation safety.** The installer overwrote an existing
  unit without backup (reproduced). Now: idempotent installs (byte-identical unit
  → "already up to date"), timestamped `.bak.<timestamp>` backup on change with
  printed rollback command, venv reuse, `--recreate-venv` opt-in. Verified by
  fresh-install / reinstall / upgrade / rollback / removal tests in isolated
  HOMEs.
- **SW-010 — Working-directory assumptions.** `python -m samwise_companion`
  fails from unrelated cwds and the docs did not warn (reproduced). Now `run.sh`
  (already cwd-safe) is the documented launcher, README/API docs state the
  working-directory requirement, and a regression test launches the app with
  cwd=/tmp plus a resource-resolution probe.
- **SW-011 — Port configuration documentation.** `run.sh` documented `PORT=9000`
  while the app reads `SAMWISE_PORT` (reproduced). Now `SAMWISE_PORT` everywhere
  (launcher, docs, installer), and a configuration-consistency test greps the
  launcher and exercises the env var.

### Low (additional review, sequential identifiers)

- **SW-012 — Unbounded concurrent job execution.** 30 simultaneous executions
  observed (reproduced). Now `max_concurrent_jobs` (default 4, validated) gates
  the worker loop.
- **SW-013 — Unbounded session table growth.** 200 cookieless page loads created
  200 session rows (reproduced). Now `session_max_active` cap trims the oldest
  sessions.
- **SW-014 — Nested transaction breaks atomicity silently.** A nested
  `transaction()` swallowed `BEGIN IMMEDIATE` and rolled the shared connection
  back mid-outer (reproduced). Now nesting raises `NestedTransaction`; the
  transaction path never swallows begin errors.
- **SW-015 — Unsanitized job lookup redirect.** `GET /tasks?job_id=../../x`
  reflected into a redirect Location (reproduced). Now job ids must match
  `[A-Za-z0-9_-]{1,64}` or the request is rejected with 400.
- **SW-016 — Challenge replay indistinguishable from success.** Replaying a
  solved challenge produced an identical evidence row (reproduced). Now replays
  return the stored result flagged `replay: true`, recorded in evidence detail.

### Tests

- Baseline: 87 tests re-run on untouched v0.1.0 → **87 passed**.
- v0.1.1 suite: **161 tests** (original suite + regression tests for every
  confirmed finding + multiprocess + installer tests), green in normal, reverse
  and seeded-randomized order (evidence in `docs/evidence/`).
- Contract updates mandated by findings: idempotency conflict (SW-004),
  setup-token PIN bootstrap and adapter PIN gate (SW-001), schema version 2.
- Real Chromium browser qualification + no-JavaScript (curl-form) qualification +
  challenge round trip — see `docs/ACCEPTANCE.md` Part B.

### Security notes

- No weakening of existing controls: Host/Origin/CSRF gates, allowlists and audit
  remain in force and re-verified.
- The Dot integration gate is unchanged: actual Dot POST/challenge/job/session/
  audio/unattended capabilities remain **unverified**; the checklist now marks
  audio as optional and non-blocking (see `docs/ACCEPTANCE.md`).

## v0.1.0 — initial proof-of-concept (2026-12-04)

- Phase 0 Integration Laboratory (12 experiments), durable SQLite job engine,
  optional Ollama adapter, security layer, dashboard, skill package, 87 tests,
  packaging. Verified evidence: real Dot fetched Ollama `/api/version`
  (`{"version":"0.32.15"}`) through its authorized browser; Dot browser POST,
  forms, session persistence, audio and unattended access remained unverified.
# 0.2.0-rc1

- Added Kayock Voice health and runtime voice discovery.
- Added durable, idempotent `speech` and `speech_stop` jobs.
- Added validated WAV persistence, browser retrieval, native Windows playback and cleanup.
- Automatic speaker playback remains disabled by default and is explicitly configurable.
- Recovery suppresses repeat audible playback after a pre-play marker is persisted.

# 0.2.0rc2

- SW-075: reject truncated, malformed, empty, oversized, overlong and unsupported WAV responses by checking physical RIFF/chunk/frame lengths.
- SW-076: bind playback state and crash recovery suppression to the persistent job id, independent of regenerated audio bytes.
- SW-077: report completed, stopped, interrupted, failed and uncertain playback separately.
- SW-078: coordinate the single Windows speaker across processes with SQLite ownership leases and targeted stop requests.
- SW-079: use canonical PEP 440 runtime version `0.2.0rc2` and Git/release label `v0.2.0-rc2`.

# 0.2.0

- Promoted the qualified RC2 implementation without architectural changes.
- Recorded actual Samwise Dot acceptance for persistent Picard synthesis, 6.269 seconds of native Windows playback, separate human audibility confirmation, and idempotent retry without duplicate playback (job `job_22c1105155ae476e8e4f08125ed7fc79`).
- Recorded successful alternative-voice selection and Eric cloned-voice playback without changing a job's explicit voice semantics.
- Recorded Father Fox as an observed provider mapping that sounded like Adam; it is not separately qualified as a distinct voice.
- Set the default provider voice identifier to `federation_computer` while retaining per-job alternative voice selection.
- Preserved approval, CSRF, localhost, idempotency, and recovery safeguards. Unattended speech, microphone integration, and continuous live conversation remain unqualified.

