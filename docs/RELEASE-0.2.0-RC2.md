# Samwise Companion 0.2.0rc2 corrective release

Git tag/release label: `v0.2.0-rc2`. Canonical Python/runtime version: `0.2.0rc2`.

## Corrective findings

| Finding | RC1 reproduction | RC2 correction | Qualification |
| --- | --- | --- | --- |
| SW-075 | Confirmed: a 46-byte WAV declaring 16,000 frames was accepted as one second. | Validate exact RIFF size, every chunk boundary, physical PCM byte count, format, rate, size and duration. | Truncated, malformed, empty, limit and genuine Kayock WAV tests pass. |
| SW-076 | Confirmed: recovery marker contained the generated audio hash. | Persist playback state under the logical job id before playback. | Nondeterministic regeneration cannot authorize replay; terminated-process recovery returns `uncertain` and suppresses replay. |
| SW-077 | Confirmed: blocking playback return was always labeled completed. A first RC2 physical attempt also proved cross-thread `PlaySound(None)` did not interrupt it. | Start controllable asynchronous playback and monitor it on the owning event-loop thread. Persist completed/stopped/interrupted/failed/uncertain separately. | Genuine targeted stop returned `stopped`, `completed:false`, and `local_playback_stopped:true` on the first stop attempt. |
| SW-078 | Confirmed: `asyncio.Lock` was process-local. | SQLite speaker ownership leases, heartbeats, targeted stop requests, stale-owner conversion. | Separate-process claim/block/stale recovery test and genuine worker termination pass. |
| SW-079 | Confirmed: RC1 runtime reported final `0.2.0`. | Single `version.py` source reports PEP 440 `0.2.0rc2`; tag/release label is `v0.2.0-rc2`. | Package, API, health, capability directory and dashboard tests pass. |

## Regression results

On Windows 11 / CPython 3.14.6, normal, reverse and deterministic random seed 13073 each completed with **299 passed, 3 skipped, 4 deselected**.

Skipped with explicit reasons: offline wheelhouse not supplied; native Linux `systemd-analyze` unavailable; disposable junction probe not permitted. Four tests were separately executed and failed before application assertions because the managed sandbox denied Git Bash/MSYS named objects (`0xC0000022`), hardlink creation (`WinError 5`, two tests), and junction creation (`Access is denied`). No security test was weakened.

## Live Windows evidence

- Kayock Voice `/models` and `/voices`: HTTP 200; Picard discovered.
- Genuine Picard WAV: 331,820 bytes, mono 22,050 Hz, 7.523 seconds, SHA-256 `c2f3381b32c68e09f72ac40af5e426c6f7bc82323b6a0031029d16da2b4d7642`.
- Targeted native playback stop: speech `stopped`, `completed:false`; stop `local_playback_stopped:true`, one attempt.
- Worker termination during playback: recovered state `uncertain`; replay suppressed.
- Identical speech retry: same persistent job, no duplicate creation.
- Isolated v0.1.4 → RC2 → v0.1.4 rollback preserved the stored message.

RC1 human-confirmed audibility remains valid evidence for the Kayock/Windows path. RC2 automated playback and stop were observed programmatically; no new RC2 human audibility claim is added here. Actual unattended or Samwise-initiated speech remains unqualified until the real Dot performs the acceptance prompt.
