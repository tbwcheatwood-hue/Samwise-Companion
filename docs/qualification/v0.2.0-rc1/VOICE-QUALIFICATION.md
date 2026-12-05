# Samwise Companion 0.2.0-rc1 voice qualification

Date: 2026-12-04 (America/Denver)

## Live service

- `GET http://10.0.0.45:8768/v1/models`: HTTP 200; `tts-1`, `tts-1-hd`, and `kokoro` advertised.
- `GET http://10.0.0.45:8768/v1/voices`: HTTP 200; `picard` advertised as Captain Picard (Piper, en-US).
- `GET https://10.0.0.45:8766/`: HTTP 200; Kayock Voice 2.0 interface responded.
- No Kayock Voice server configuration was changed.

## Genuine synthesis and playback

Preliminary sample:

- Voice: `picard`; response format: WAV.
- Size: 143,916 bytes; RIFF/WAVE signature validated.
- Native synchronous Windows playback completed.
- Human operator reported: “I heard it.”

End-to-end Companion job:

- Job: `job_735db64991c64bb5867c964c770fda20`.
- Submission: HTTP 201, `created: true`, persistent `speech` job.
- Synthesis: completed on attempt 1; voice `picard`.
- WAV: 140,332 bytes, mono, 22,050 Hz, 3.181 seconds.
- SHA-256: `4845cd3cc406f4f0ff1a12188ac08c5672fcbe0d77732e0e89e9db5ae041fa1b`.
- Windows backend: `winsound.PlaySound`; automated playback completion: true.
- Human operator reported: “i heard it again.”
- Identical idempotent retry: HTTP 200, `created: false`, same job id; no second job and no retry playback.

The stored machine result deliberately retains `human_confirmed_audible: false` because the human confirmation occurred in the qualification conversation rather than as a trusted application input. This document records the separate human observation.

## Tests

- Focused voice, version and API tests: 24 passed.
- Regression suite excluding sandbox-incompatible filesystem cases: passed to 100%.
- Not runnable in the managed Windows sandbox: Git Bash/MSYS named-object test, hardlink creation tests, and junction creation test. Windows returned access denied before application code executed. These tests were not weakened or rewritten.
- Live checks covered service connectivity, voice discovery, genuine Unicode-capable synthesis, WAV validation, native playback, persistent result retrieval and duplicate-request suppression.
- Mocked tests cover discovery parsing, Unicode request fidelity, invalid WAV rejection, WAV persistence, and refusal of speaker playback unless globally enabled.

## Claim boundary

The primary attended acceptance milestone passed. Unattended Dot operation has not been demonstrated and is not claimed. Local stop affects Windows playback only; Kayock Voice does not advertise remote synthesis cancellation.
