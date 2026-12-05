# Copy-ready Samwise Dot acceptance prompt

Open `http://127.0.0.1:8787/` in your authorized browser and perform only the documented Companion operations below.

1. Read `/api/version`, `/api/capabilities`, and `/api/voice/status`. Report the exact version, whether the voice service is healthy, the default voice, and whether automatic playback is enabled.
2. Establish one browser session, read the CSRF token from the page metadata, and keep the same cookies.
3. Submit one durable `speech` job through `POST /api/jobs` using voice `picard`, text `Samwise voice acceptance test`, `play: true`, and a unique idempotency key beginning `dot-speech-acceptance-`.
4. Poll `/api/jobs/{id}` until terminal. Report the job id, state, attempt count, synthesis status, WAV metadata, playback result, and exact error if any.
5. Ask the human whether the speech was audible. Keep this human observation separate from automated playback completion.
6. Submit the exact same request with the exact same idempotency key. Verify `created: false`, the same job id, and no duplicate audible playback.
7. Retrieve the original result again after at least 30 seconds.
8. Do not change settings, approve jobs, probe other hosts, or claim remote synthesis cancellation. If automatic playback is disabled, stop and ask the human to enable it; do not attempt to bypass the policy.

Return a concise evidence report. Do not claim unattended operation from this attended test.
