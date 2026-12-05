# Samwise Companion by Kayock 0.1.3 — corrective release (historical; superseded by [0.1.4](RELEASE-0.1.4.md))

**Decision: Windows foreground qualification passed within the scope below.** This is a Windows-first source release, not a fully qualified cross-platform product or a verified Dot integration. Native Ubuntu execution and actual Samwise Dot acceptance remain open. No persistent service was installed, no unrelated application was altered, and no existing model or user credentials were used for qualification.

## What changed

All twelve supplied findings SW-062–073 were confirmed in the intake by archive inspection, source inspection or execution. The per-finding [ledger](FINDINGS.md) distinguishes those evidence types. The prior source tree is not a trusted qualification oracle: all 165 listed members hash correctly under its **wrong** directory, and none exist relative to its manifest. The original ZIP SHA-256 matched `e29fc647d60a1e8fcb875484d0cd8c49e6207117102bca277b0f59b368db21b4`. `qualification/intake.json` records every comparison.

- [Engine and database](ENGINE-013.md): a claim, current attempt and live lease now determine which execution can finish or retry. Recovery and renewal recheck eligibility at the write. Accepted cancellation wins over a later completion; approval validity and expiry belong to the same decision transaction as job release. Migrations are transactional. A DB fence cannot reverse an external effect already accepted by another program.
- [Runtime](RUNTIME-013.md): native private storage under `%LOCALAPPDATA%`, checked Windows ACLs, loopback-only browser operation, private out-of-band bootstrap, non-bearer session handles, configuration validation, exact accepted text and diagnostic receipts. The only implemented external application adapter is the configurable local Ollama adapter; there is no generic command runner. Inference is off by default and was never exercised against a real model.
- [Deployment](DEPLOY-013.md): native PowerShell install/run/uninstall and Bash wrappers share version, destination and ownership rules. No preflight refusal may enroll or chmod an unrelated directory. Offline installation uses an explicitly supplied wheelhouse. Upgrades use an operator-selected trusted snapshot and separate release/data trees; rollback selects the old pair. Systemd rendering is separate from service installation.
- Two independent audit tests caught a duplicate HTML denial record and an invalid PIN being attributed to a human. The engine is now the sole source of a decision event. A real Chromium no-JS form also exposed an Origin/referrer interaction; the fix preserves the strict Origin check.
- Follow-up SW-013 review: a fault during session eviction left the old implementation above its configured cap, and refreshing a session returned stale metadata (`session-before.log`). Creation and eviction now commit together, refresh uses a guarded `UPDATE … RETURNING`, and visit increments return their own committed count. Tests cover a genuine SQLite abort and the committed row.

## How qualification was run

Windows 11 x64 build 26300, CPython 3.14.6, SQLite 3.50.4. The unchanged original suite ran first with its own pins (pytest 9.0.2): **44 passed, 32 failed, 138 setup errors, 4 skipped, 218 collected**. Windows lacks `os.getuid()`; the original suite also assumed Bash, POSIX modes, Unix paths and a developer wheelhouse. See `qualification/baseline.log`. The range SW-001–061 was assessed against the supplied implementation and tests; SW-030 is withdrawn. No separate 0.1.0 or 0.1.1 source artifact was supplied, so historical claims about those versions cannot be rerun or authenticated.

The final tests use pytest 9.0.3. Each order collected its own suite against the same frozen source; a separate check compared the full node-ID sequences, not just totals. Normal and reverse are exact inverses; the seeded run has the same members in a different order. Every run used its own scratch directory.

- normal: 285 passed, 1 skipped in 77.83s (0:01:17) (exit 0).
- reverse: 285 passed, 1 skipped in 78.93s (0:01:18) (exit 0).
- random: 285 passed, 1 skipped in 78.21s (0:01:18) (exit 0).

The single platform skip in the Windows orders is `test_native_unit_syntax_without_installing_a_service`, which requires a native Linux `systemd-analyze`. No substitute was counted as passing. See `qualification/matrix-release-*.log`, `strict-release.log` and `ordered-evidence.json`. The executable/test input fingerprint was `9b2a5240cf41db67d7e2a760262791d4244e624bc8a259be53cc076ef73ea7b0`; the internal release manifest separately covers the documentation, assets and embedded logs.

Other evidence:
- `spawn-final.log`: two concurrently live spawned processes owned different rows at the same instant; the three-process queue-drain test checked 24 jobs and one claim per job. Tests also cover crash/recovery and graceful release with active work. This is not a sustained-load, power-loss or arbitrary-filesystem guarantee.
- `fault-final.log`, `intact-engine-counterexamples.log`, and the final ordered suites: SQL trigger abort, re-opened database checks, migration fault rollback, interleaved lease renewal and conditional approval writes. The focused execution file failed 29 cases against the original implementation. Synthetic local fixtures are not real-device or provider evidence.
- `browser-final-release.log`: real Edge Chromium, fresh contexts with JavaScript **disabled and enabled**, including retained session, Unicode/whitespace-preserving form POST, counter, unique challenge, job result and evidence. The enabled context also verified JSON fetch/echo and UTF-8 length. No audible playback or device identity is inferred.
- `deploy-qualification-03.log` and `lifecycle-windows.log`: private offline native installation and repeat installation, import from a schema-2 database produced by original code, actual PowerShell foreground launch and HTTP access, group-targeted Ctrl+Break and observed lifespan shutdown, default removal retaining data, confirmed purge and reopening the unchanged old database. Windows PowerShell returned exit 3 on one console interruption even though shutdown completed. This did not test a human Ctrl+C keypress, automatic login startup, service registration or a full restart of the historical Linux application.
- `compile-release.log`, `lint-release.log`, `syntax-js.log`, `inventory-release.log`: Python compilation and pyflakes, JavaScript syntax, Jinja compilation and referenced-template resolution, source fingerprints and WAV metadata. The Bash wrappers passed syntax checks under Git Bash; this is **not** Ubuntu qualification.
- `advisory.log`: the old dev pin pytest 9.0.2 had PYSEC-2026-1845. `advisory-final.log`: no known advisory reported for the corrected runtime/dev pins at scan time. Windows colorama is now pinned. Package versions are pinned, but wheel hashes/signatures are not part of this source distribution. Use trusted wheels. `pinned-final.log` gives the actual local stack including the separate browser driver.

## Failures and evidence policy

All of the following original, negative-control or intermediate commands returned nonzero. Their outputs were retained; they are not final passes:

- `advisory.log`: exit 1.
- `baseline.log`: exit 1.
- `browser-first.log`: exit 1.
- `decision-before.log`: exit 1.
- `intact-engine-counterexamples.log`: exit 1.
- `intermediate-2.log`: exit 1.
- `intermediate.log`: exit 1.
- `lint-first.log`: exit 1.
- `session-before.log`: exit 1.

`intermediate.log` includes an in-process test peer that the new loopback check correctly refused; fixtures now explicitly model a local socket peer. `intermediate-2.log` exposed an HTTP status regression and a POSIX mode assertion on Windows. `browser-first.log` exposed the no-JS form-origin rejection. `lint-first.log` found an unused import. Earlier deployment qualification exposed an incomplete offline wheelhouse; no network fallback was accepted. `matrix-a-*` includes development runs during edits: even a green pytest run with changed source fingerprint is not used as release evidence. `matrix-final-*` refers to the **prior** frozen candidate before the added session transaction tests. Only `matrix-release-*` qualifies the delivered runtime and tests.

Raw command output is in `qualification/`. Its JSON companions, where present, contain argv, result, timing and source fingerprints. The package excludes databases, tokens, browser profiles, virtual environments, caches, downloaded wheels and old developer screenshots. Any ephemeral credential redactions in exported command output are counted in `qualification/log-policy.json`. Old reports remain available in the original ZIP and are not merged into this release's evidence.

## Remaining gates and operating limits

1. Run the complete suite and native foreground install/upgrade/rollback/removal on a supported Ubuntu host with a matching wheelhouse; verify the generated unit with the native parser/manager. No WSL, Docker or persistent host service was used here.
2. Perform `ACCEPTANCE.md` Part C with the **actual** Dot and a consenting operator. Physical presence, independence of PIN entry, audio playback, unattended use and actual external model behavior were not measured. A PIN establishes possession, not identity; use a strong private value in a separate trusted operator context.
3. Use a fixed, private local filesystem with a trusted operator. Receipts guard accidental misuse; they do not protect against a malicious account controlling the files. Stop all instances before maintenance. Filesystem removal is not atomic across I/O errors; concurrent hostile filesystem changes are outside this model.
4. SQLite permits one writer at a time; diagnostic counters are process-local and best-effort audit writes can fail. The evidence database is not tamper-evident. Clock shifts, hostile DB writers, network storage, older Windows/Python combinations and sustained load remain unqualified. A changed database after cutover is not automatically merged back on rollback.

The external `.sha256` and `extraction-verification.txt` sit beside the ZIP: they are computed **after** it is closed. From a fresh extraction, `cd samwise-companion-0.1.3` and run `python -I tools/verify_release.py` before launch. The verifier checks the exact file set and each SHA-256 digest; no self-referential archive checksum is claimed inside the ZIP.
