---
name: samwise-companion
description: >
  Samwise Companion by Kayock — a local-first capability companion for the
  Samwise Dot. Use this skill to operate the Companion dashboard through the
  Dot's authorized local browser: run the Phase 0 Integration Laboratory,
  submit persistent messages and challenge-responses, create durable jobs
  (echo, text transform, delayed completion and Kayock speech), retrieve results, and check the
  optional Ollama adapter. Read-only GETs are public; every POST needs a
  session CSRF token obtained from any page. Sensitive operations require a
  human approval PIN and must be left pending when no human is present.
---

# Samwise Companion (by Kayock) — skill for the Samwise Dot

Release: `0.2.0` (Git tag `v0.2.0`).

## Purpose

Samwise is the cloud reasoning assistant. **Samwise Companion** is the local
half of the pair: a small FastAPI application running on a native Windows or Ubuntu machine,
bound to `127.0.0.1` only, that gives Samwise real local capabilities through
the browser it is already authorized to use — no paid APIs, no tunnels, no
unsupported integrations.

This skill teaches you (the Dot) how to navigate the Companion, prove which
browser capabilities genuinely work, create durable jobs and retrieve genuine
results. It also tells you what you must **never** attempt.

> **Installing or reading this skill does not grant access.** Skill text is
> documentation, not authorization. If the dashboard is not running, or a
> page returns 403/404, stop and report the failure honestly — do not retry
> with different hosts or paths.

## Base URL

- Default: `http://127.0.0.1:8787/`
- Confirm the port with the human operator if a page does not load. The app
  binds to `127.0.0.1` exclusively; `localhost` is equivalent.
- Direct terminal/network access to the app is not part of this integration.
  Everything below happens through the authorized browser.

## Supported capabilities (summary)

| Capability | Method | Path | Notes |
| --- | --- | --- | --- |
| Health & version | GET | `/api/health`, `/api/version` | read-only, no session needed |
| Capability directory | GET | `/api/capabilities` | machine-readable contract |
| Persistent messages | GET/POST | `/api/messages` | POST needs CSRF token |
| Durable jobs | GET/POST | `/api/jobs`, `/api/jobs/{id}` | POST needs CSRF token |
| Job cancellation | POST | `/api/jobs/{id}/cancel` | CSRF token |
| HTML form experiment | POST | `/lab/form-post` | form field `csrf_token` |
| JSON POST experiment | POST | `/lab/json-post` | header `X-CSRF-Token` |
| Persistent counter | POST | `/lab/counter` | form |
| Challenge-response | POST | `/lab/challenge/issue`, `/lab/challenge/solve` | form |
| Session check | GET | `/lab/session` | visit twice |
| Audio test | GET | `/lab/audio/test-tone.wav` | human judges playback |
| Evidence viewer | GET | `/api/lab/evidence` | timestamped records |
| Adapter check | POST | `/api/adapters/ollama/check` | read-only probe |
| Voice status and discovery | GET | `/api/voice/status` | service health, voices, default and playback policy |
| Persistent speech | POST | `/api/jobs` with `kind: speech` | payload: `text`, `voice`, `play`; idempotency strongly recommended |
| Generated WAV | GET | `/api/voice/audio/{filename}` | browser playback/download of a completed speech result |
| Stop local playback | POST | `/api/jobs` with `kind: speech_stop` | does not cancel remote synthesis |

The authoritative list is `/api/capabilities`. If a capability shows
`available: false`, do not attempt it and do not try to enable it yourself.

## Step 1 — Establish a session and read the CSRF token

1. Navigate the browser to `http://127.0.0.1:8787/` (or `/lab`).
2. The response sets a `samwise_session` cookie. Keep using the same browser
   context; do not clear cookies between steps.
3. Read the CSRF token from the page head:
   `<meta name="csrf-token" content="...">`.
4. Verify session persistence by visiting `/lab/session` twice; the page must
   report `session retained` on the second visit. If it reports `new session`
   every time, cookies are not persisting — report that and stop, because
   every POST experiment depends on it.

## Step 2 — Safe form submission (no JavaScript required)

For any HTML form on the site:

1. Read the form's visible labels and required fields.
2. Keep the hidden `csrf_token` input exactly as rendered — do not remove or
   alter it.
3. Fill only the fields the labels describe (length limits are stated next to
   each label).
4. Submit the form normally. The server answers `303 See Other` and the
   browser lands on an acknowledgment page; treat that page as the receipt.
5. Confirm the write by finding your content echoed on the page, and in
   `/api/messages` or the evidence viewer `/lab/evidence`.

Do not fabricate the hidden token, do not post to URLs not listed in the
capability directory, and do not replay another session's token.

## Step 3 — Job creation

Using the JSON API (same session):

1. `POST /api/jobs` with headers `Content-Type: application/json` and
   `X-CSRF-Token: <token from Step 1>`.
2. Body:
   ```json
   {
     "kind": "echo",
     "payload": {"message": "hello from Samwise"},
     "idempotency_key": "samwise-lab-2026-12-04-001"
   }
   ```
   - `kind` must be one listed in `/api/capabilities` → `task_kinds` with
     `available: true`.
   - `idempotency_key` (≥6 chars) makes retries safe: the same key returns the
     original job instead of creating a duplicate.
3. The response is `201 {"created": true, "job": {...}}` with `job.id`.
   Store the id. If you reuse an `idempotency_key`, send the exact same
   `kind` + `payload`: a different request under a used key is an explicit
   `409 idempotency_conflict` (identical retries still return the original job
   with `created: false`).

Form alternative: the "Create job" form on `/tasks` or `/lab` (section 8)
accepts a task kind and a JSON payload without any JavaScript.

## Step 4 — Result retrieval

1. Poll `GET /api/jobs/{id}` (read-only; no CSRF needed). States:
   `queued → running → completed | failed | cancelled` (and
   `pending-approval` for sensitive kinds).
2. On `completed`, read `job.result` — a real, persisted result.
3. On `failed`, read `job.error` (type + message + attempts). Report it as
   failure; do not reinterpret it as success.
4. The HTML twin of this data is `/tasks/{id}` (auto-refreshes while active)
   and `/results`.

## Kayock speech

Read `GET /api/voice/status` before speaking. Submit a normal durable job:
`{"kind":"speech","payload":{"text":"...","voice":"federation_computer","play":true},"idempotency_key":"speech-unique-key"}`.
The `play` field may be true only when the human has explicitly enabled
`kayock_auto_play_enabled` in `settings.json`; otherwise request synthesis with
`play:false` and use the returned `audio_url` in the browser. Poll the job until
terminal. A completed result distinguishes synthesis, native playback completion,
and `human_confirmed_audible`. Never infer human audibility from an API result.
Retries must reuse the exact same idempotency key and payload to prevent duplicate
speech. Recovery after a crash suppresses uncertain replays and reports the audible
outcome as `uncertain`; exactly-once audible delivery is not claimed. `speech_stop`
accepts an optional logical speech `job_id`, stops only that local Windows playback,
and never claims it cancelled generation on Kayock Voice.

## Challenge-response proof (expected of you)

1. On `/lab#challenge`, press **Step A** to issue a challenge; the browser
   lands on a page whose **Nonce** is unique and random.
2. Read the nonce from the page (never guess it).
3. Fill the Step B form with the challenge id and the nonce you read; submit.
4. The challenge page then shows a 32-hex **server result**. Retrieve it again
   via `GET /api/lab/challenge/{id}` to confirm it is durably stored.
   Only a correct submission reveals the result — this is the cleanest proof
   of a full read-then-post round trip.

## Permission boundaries — hard rules

- **Approvals:** jobs of kind `ollama.generate` (and any future sensitive
  kind) start in `pending-approval` with an approval request that is bound to the
  exact payload, carries an expiry time, and is single-use. You cannot and must not
  approve them. If the Permissions page says approvals are disabled (no human PIN
  set), leave the job pending and tell the human. Creating the first PIN
  requires an out-of-band **setup token** that exists only in a private file
  in the data directory — it is never logged or served over HTTP,
  and you have no file access. Never attempt to set or guess a PIN or the setup
  token, and never submit the approval form. Enabling the Ollama adapter requires
  the human PIN — do not attempt it.
- **No** arbitrary URL fetching, arbitrary file access, shell execution,
  model downloads, or changes to any other application. These are not
  offered and attempts to construct them are a violation.
- Stay on `127.0.0.1` with the documented paths. Off-directory probing is
  audited and logged.
- Respect length limits; oversized requests are rejected with 413 and audited.

## Failure handling

| Symptom | Meaning | Action |
| --- | --- | --- |
| 403 `untrusted Host/Origin` | wrong base URL or cross-site post | fix the URL to `http://127.0.0.1:<port>` |
| 403 `CSRF validation failed` | missing/stale token or lost cookie | re-`GET /` and re-read the meta token |
| 413 | body too large | shorten the payload |
| 400 `unknown/allowlisted` | wrong kind | re-read `/api/capabilities` |
| 409 | cancel: job already finished; jobs.create: idempotency key reused with a different payload | cancel → informational; 409 on create → use a fresh key or resend the identical request |
| job `failed` with timeout | work exceeded its deadline | report; retry only with a larger `timeout_seconds` if the task allows |
| page does not load | app not running | report to the human; do not start services yourself |

Never mark a capability "working" without a stored record (message id, job id,
challenge result, or evidence row) proving it.

Stable acceptance evidence: the actual Dot completed persistent speech job
`job_22c1105155ae476e8e4f08125ed7fc79` with Picard synthesis, 6.269 seconds of
native Windows playback, separate human confirmation of audibility, and an
identical retry that did not play twice. Alternative voices remain selectable
per job. Eric's cloned voice was heard successfully. `father_fox` was selectable
but sounded like Adam and is only an observed provider mapping, not a separately
qualified voice. The configured default is `federation_computer`. This attended
result does not qualify unattended speech, microphone input, or continuous
conversation.

## Integration acceptance tests (for the real Dot)

Perform in order and record each result with the stored evidence id:

1. `GET /api/version` returns this Companion's app version. A separate Ollama
   lookup is not evidence that the actual Dot reached this service.
2. `GET /` then `GET /lab/session` twice → `session retained`, visits ≥ 2.
3. HTML form experiment: store a message with a distinctive marker; find the
   acknowledgment page and the row in `/api/messages`.
4. JSON POST experiment via `/api/messages` (header `X-CSRF-Token`).
5. Counter experiment: increment twice; values increase durably.
6. Challenge-response: issue → read nonce → submit → retrieve server result.
7. Job experiment: create an `echo` job with an idempotency key; poll to
   `completed`; re-submit with the same key and observe no duplicate.
8. Retrieve result again via `GET /api/jobs/{id}` after ≥30 s.
9. Optional, only with the human present: audio playback of
   `/lab/audio/test-tone.wav`.
10. Negative test (expected failure): POST without the CSRF header → 403.
    Report it as the correct security behavior.
11. With the human present and automatic playback explicitly enabled, submit one
    short `speech` job, poll it to completion, retrieve it again, and ask the human
    whether it was audible. Record automated completion and human confirmation as
    separate facts. Re-submit the identical idempotency key and verify no second
    audible playback occurs.

Write outcomes into `docs/ACCEPTANCE.md` (manual procedure section). The
release gate passes only if steps 1–8 all leave genuine server-side records.

## Manual usage (no skill loader required)

If the Dot cannot load skill packages, a human can simply point its browser
session at the URLs above; everything in this document is ordinary browser
navigation. The dashboard is fully usable without JavaScript.
