# Samwise Companion by Kayock 0.1.4 — release portability correction

**Decision: SW-074 is repaired and qualified on native Windows within the scope below. Native Ubuntu execution of this exact archive was not performed on the development host and remains an operator gate.** No application, job-engine, authorization, schema or deployment-architecture code was changed. Actual Samwise Dot integration is a separate acceptance gate and was not exercised or simulated.

## SW-074 — what was wrong and how it was established

An operator ran the published v0.1.3 ZIP on Linux: 282 passed, 3 failed, 1 skipped; manifest and external checksum verified. The reported cause was CRLF in the packaged `install.sh` and `uninstall.sh`.

Independent inspection of the checksum-pinned v0.1.3 archive (`logs/sw074-input-bytes.log`, SHA-256 `7cb3cf20…9da4e`):

| File | LF | of which CRLF |
|---|---|---|
| `install.sh` | 6 | 6 |
| `uninstall.sh` | 5 | 5 |
| `run.sh` | 8 | 0 |

The archived command line is the exact bytes `set -euo pipefail\r\n`. A POSIX Bash treats the carriage return as part of the option name, which gives `set: pipefail: invalid option name`. The defect is therefore **confirmed by byte inspection**.

**Not reproduced here.** Git for Windows' Cygwin-based Bash accepts the same bytes (`install.sh --version` and `uninstall.sh --version` exit 0 with the archived bytes; see `sw074-input-bytes.log` and `sw074-negative-control.log`). No WSL, Docker or native Linux host was used (and none is needed or permitted for this project). The Linux failure itself is operator-reported evidence that this report accepts; it was not re-executed by the developer. Two attempts to force the error under Windows Bash failed their own assertions and are retained, not hidden.

### Shared root cause (not a one-off typo)

1. Scripts were authored on Windows with CRLF translation and nothing declared a line-ending convention.
2. The manifest proves **identity** of bytes, not that a Linux interpreter can run them. v0.1.3's own verification therefore passed a broken script.
3. Windows qualification never executed these scripts with a Linux Bash (the Windows tests drive PowerShell), so the original v0.1.3 suite is blind to this class of defect here: pristine v0.1.3 on Windows still gives **285 passed, 1 skipped** (`matrix-v013-baseline-normal.log`).
4. Installation "rejection" tests asserted only a nonzero exit status. A shell parse failure, a missing interpreter or an earlier unrelated refusal satisfies that assertion just as well as the intended safeguard.

## Repairs

- `install.sh` and `uninstall.sh` are LF. `run.sh` already was. Nothing else in `packaging/` changed; the systemd unit was already LF.
- `.gitattributes` (new): `* -text` (the manifest hashes exact bytes, so nothing is ever converted by default); `*.sh`, `*.bash`, `*.service`, `MANIFEST.sha256` and itself are `text eol=lf`; `*.ps1` is `text eol=crlf`; `*.wav` is binary.
- `tools/verify_release.py`: rejects a CR in any `.sh`/`.bash` file or any file whose first line is a shell shebang, **after** the checksum matches, so a correctly checksummed CRLF script is still refused. Run it from the extracted root exactly as before. Non-shell files (Markdown, logs, PowerShell, WAV) legitimately contain CR and are not examined.
- Tests (`tests/test_release_layout.py`): shipped scripts; three correctly checksummed CRLF fixtures (`.sh`, `.bash`, extensionless shebang); `.gitattributes` rules; LF service unit and CRLF PowerShell launchers; no false positive for CR in non-shell files.
- Tests (`tests/test_install_uninstall.py`): `test_sw074_bash_entrypoints_parse_and_execute` runs `bash -n` and the real launchers (`--version`, and the `run.sh` not-installed refusal with its exact message) when a Bash exists: `SAMWISE_TEST_BASH`, Git Bash beside `git` on Windows, or `bash` on PATH on Linux. It skips only when no Bash exists; the byte-level checks still run. On Linux this test fails with CRLF scripts. On Windows Git Bash it cannot detect CR, so the byte-level tests, the release verifier and the Linux run are the actual guards.
- All 12 nonzero-only rejection assertions in the installation module (`returncode != 0`) now use `refused()`: exit status exactly 1 **and** `samwise-companion: <specific reason>` on stderr, using the strings the application emits. The bundled-pip failure case also still checks `No matching distribution`.
- Version 0.1.4 everywhere through `samwise_companion/version.py` (API, health, capability directory, footer, both installers' `--version`, venv receipt, README, UPGRADING, browser and lifecycle harnesses). Data directories and markers are version-independent; a v0.1.3 data directory remains valid.

### Scope of change

`qualification/scope-diff-vs-v0.1.3.json` lists every changed, added and removed file against the published v0.1.3 tree, with hashes. Runtime code: `samwise_companion/version.py` only. `packaging/deploy.py`, the job engine, approvals, database, configuration and templates are byte-identical to v0.1.3.

## Qualification (Windows 11 build 26300, CPython 3.14.6, SQLite 3.50.4, pytest 9.0.3)

| Check | Result | Evidence |
|---|---|---|
| Pristine v0.1.3 ZIP re-extracted, full suite before any change | 285 passed, 1 skipped (286 collected) | `matrix-v013-baseline-normal.*` |
| Negative control: archived CRLF bytes in an otherwise valid, checksum-correct tree | verifier exit 1 with `shell script requires LF line endings: install.sh`; release-bytes test fails; repaired tree passes (96 hashes) | `sw074-negative-control.log` |
| Strict collection (`--strict-markers --strict-config`) | 294 collected | `strict-v014.*` |
| Normal, reverse, seeded-random (13073) full suites | 293 passed, 1 skipped each; distinct node-order hashes; source fingerprint unchanged before/after | `matrix-v014-normal/reverse/random.*` |
| Installation + release-layout modules | 37 passed, 1 skipped | `deployment-v014-install.*` |
| Real multiprocess (spawn) lease and queue tests | 5 passed | `spawn-v014.*` |
| Database fault injection and decision audit | 32 passed | `fault-v014.*` |
| Real Edge, JavaScript disabled and enabled | all workflows, zero uncaught page errors | `browser-final-v014.*` |
| Native PowerShell lifecycle (install, repeat install, import, launch, console break, removal, purge) | passed (PowerShell exited 3 on the console break although lifespan shutdown completed, as in v0.1.3) | `lifecycle-windows-v014.*` |
| Side-by-side v0.1.3 → v0.1.4 upgrade, data reopened by both versions, rollback to v0.1.3, removal, confirmed purge | passed | `upgrade-v014.*` |
| Compilation, `pyflakes`, JavaScript syntax, templates/inventory, `pip check` | clean | `compile-v014`, `lint-v014`, `syntax-js-v014`, `inventory-v014`, `pins-check-v014` |
| Bash syntax (`-n`) and `--version` of all three scripts under Git Bash | exit 0 | `bash-syntax-v014-*`, `bash-version-v014.*` |
| Dependency advisories for pinned runtime/dev packages | none known at scan time | `advisory-v014.*` |

The single skip in every ordered run is `test_native_unit_syntax_without_installing_a_service` (needs a native Linux `systemd-analyze`). The 293 passes include the 8 new tests; the baseline's 285 are unchanged.

Raw logs and their JSON companions (argv, exit, timing, fingerprints) are in `docs/qualification/`. `docs/qualification/v0.1.3/` is the unchanged v0.1.3 evidence and describes that release only. `sw074-intake.log` and `sw074-intake-confirmed.log` are failed intermediate attempts to reproduce the Linux error on Windows and are kept as such.

## Remaining gates and limits

1. **Ubuntu:** run the full suite and installer on a native Ubuntu host with a matching wheelhouse, e.g. `SAMWISE_TEST_WHEELHOUSE=… python -m pytest tests`. Expected: the LF scripts parse, and the Bash entrypoint test, installation module and layout tests pass; `test_native_unit_syntax_without_installing_a_service` runs where `systemd-analyze` exists. Until then no Ubuntu pass is claimed for 0.1.4.
2. The CR check covers `.sh`/`.bash` and shell shebangs. It does not validate other Linux-consumed formats beyond the `.service` unit test.
3. `.gitattributes` protects Git checkouts only; it is irrelevant to the ZIP, whose bytes are fixed and checked by the manifest and verifier. A checksum detects change; it is not a publisher signature.
4. Everything in [`CORRECTIVE_REPORT.md`](CORRECTIVE_REPORT.md) (v0.1.3) about Dot, real inference, human identity, hostile filesystem actors, sustained load and clock changes still applies.
