# Samwise Companion 0.2.0 stable qualification

Release date: 2026-12-04 (America/Denver)

Git tag and canonical runtime version: `v0.2.0` / `0.2.0`.

## Decision

Stable publication is qualified for the Windows-first, localhost, attended
browser-mediated speech scope documented here. The implementation is the
accepted RC2 design with no architecture rewrite. Existing messages, jobs,
evidence, approval controls, CSRF protection, loopback binding, and rollback
paths remain intact.

This decision does not qualify unattended speech, microphone integration,
wake-word handling, continuous live conversation, real Ollama inference, or a
native Ubuntu service lifecycle.

## Actual Samwise Dot acceptance

The real Dot independently discovered the live RC2 instance and its speech
capabilities, composed its first spoken message, and submitted persistent job
`job_22c1105155ae476e8e4f08125ed7fc79`. The spoken text is intentionally not
published.

The durable machine record reports:

- state `completed`, one attempt, Picard synthesis completed;
- mono 22,050 Hz, 16-bit WAV, 138,240 frames and 276,524 bytes;
- duration 6.269 seconds;
- native `winsound.PlaySound` playback state `completed`;
- identical idempotent retry returned the existing job and did not play twice.

The application result correctly leaves `human_confirmed_audible:false`; human
audibility is not inferred from an API. Separately, the operator confirmed that
the first message was audible and played exactly once.

The Dot selected alternative voices without changing the application default
and successfully spoke using Eric's cloned voice. `father_fox` was selectable
but sounded like Adam; this is an observed provider mapping, not qualification
of Father Fox as a distinct voice. Kayock Voice itself was not modified.

The provider identifier `federation_computer` was returned by live discovery as
“Federation Computer” and is the stable configured default.

## Regression and environment boundaries

Before stable edits, the complete 306-test RC2 collection produced **299
passed, 3 skipped, 4 environment-denied** in 76.89 seconds. The four failures
occurred before application assertions: Git Bash/MSYS named-object creation
returned `0xC0000022`, two hardlink probes returned `WinError 5`, and junction
creation was denied. The three explicit skips were: no trusted offline
wheelhouse supplied, native Linux `systemd-analyze` unavailable, and a
disposable junction probe not permitted. These tests were not weakened.

Stable source qualification repeated the sandbox-compatible suite in normal,
reverse, and deterministic random order (seed 13073). Each ordering produced
**300 passed, 3 skipped, 4 deselected**; durations were 94.76, 111.83, and 96.60
seconds, and all three ordered-node fingerprints were distinct. Strict
collection found 307 tests; compilation and pyflakes lint passed. Package
manifest verification and a
fresh-extraction verification are also part of the final gate. Raw stable
outputs are retained under `docs/qualification/v0.2.0/`.

## Privacy and publication

The release excludes runtime databases, setup tokens, credentials, private
conversation content, generated or cloned voice samples, browser profiles,
virtual environments, and deployment-only settings. Public evidence uses the
job identifier and non-content audio metadata only.
