# API Reference — Samwise Companion 0.2.0

Platform and evidence scope: Windows is primary, Ubuntu secondary. POSIX modes refer only to Ubuntu; Windows uses filesystem ACLs. Actual attended Dot speech acceptance is recorded in `RELEASE-0.2.0.md`; real Ollama inference, unattended speech, microphone input, and continuous conversation were not qualified.

Base URL: `http://127.0.0.1:8787` (loopback only). The machine-readable contract is
`GET /api/capabilities`. All responses are JSON with an `"ok"` boolean. Timestamps are
UTC ISO-8601.

**Session & CSRF (for unsafe requests only).** `GET` any HTML page (e.g. `/`) to
obtain the `samwise_session` cookie, then read `<meta name="csrf-token" content="…">`
from that page. Send the token with every POST:

- JSON requests: header `X-CSRF-Token: <token>`
- HTML forms: hidden field `csrf_token`

Read-only GETs require no session. Errors: `400` invalid input, `403` rejected by
policy (Host/Origin/CSRF/disabled), `404` unknown, `405` wrong method, `409` conflict,
`413` body too large, `422` schema violation, `502` adapter failure.

**Deliberate GET side-effects (disclosed).** GET endpoints never perform unsafe
operations, but a few append telemetry rows — that is their laboratory purpose:
`GET /api/health`, `/api/version`, `/api/capabilities`, `/api/jobs/{id}`,
`GET /api/lab/challenge/{id}` and `GET /lab/session` append `lab_evidence` rows
(and `/lab/session` increments its own visit counter, which *is* the experiment).
HTML pages also establish or refresh browser sessions. No GET creates, modifies
or cancels a job or message. These endpoints are not zero-write health probes.

---

## Identity

### `GET /api/health`
```json
{"ok": true, "status": "healthy", "app": "Samwise Companion", "vendor": "Kayock",
 "version": "0.2.0", "schema_version": 2, "time": "2026-12-04T04:01:22.100+00:00",
        "diagnostics": {"evidence_write_failures": 0, "job_event_write_failures": 0, "audit_write_failures": 0},
 "uptime_seconds": 12.4, "binding": "http://127.0.0.1:8787",
 "jobs": {"queued": 0, "running": 0, "pending-approval": 0, "completed": 2,
          "failed": 0, "cancelled": 0},
 "messages_total": 2, "evidence_total": 31, "adapters": {"ollama": "disabled"}}
```

### `GET /api/version`
```json
{"ok": true, "app": "Samwise Companion", "vendor": "Kayock", "version": "0.2.0",
 "schema_version": 2}
```

### `GET /api/capabilities`
Returns the full directory: `schema_version`, `app`, `session_model`,
`capabilities[]` (each with `id`, `method`, `path`, `csrf`, `available`,
`description`, and where applicable `body`/`verified`/`requires`), `task_kinds[]`
and `never_allowed[]`. Treat `available: false` as "exists but disabled by policy —
do not attempt".

### `GET /healthz`
Plain-text `ok` (for scripts and service monitors).

## Messages

### `GET /api/messages?limit=50`
```json
{"ok": true, "items": [{"id": 2, "channel": "lab-json",
  "content": "JS fetch POST with X-CSRF-Token header", "source": "json-post",
  "created_at": "2026-12-04T04:03:19.313+00:00"}]}
```

### `POST /api/messages` (JSON, CSRF)
Body: `{"content": "string 1..4000", "channel": "string 1..64 (optional)"}` →
`200 {"ok": true, "message": {...}}`. Stored durably; recorded as evidence.

## Jobs

### `GET /api/jobs?state=queued&kind=echo&limit=100`
`{"ok": true, "jobs": [ … ]}` — job shape below.

### `POST /api/jobs` (JSON, CSRF)
```json
{"kind": "echo", "payload": {"message": "hello"},
 "idempotency_key": "samwise-lab-2026-12-04-001", "timeout_seconds": 15}
```
- `201 {"ok": true, "created": true, "job": {…}}` on creation;
  `200 … "created": false` when the `idempotency_key` matches an existing job with the
  **identical canonical request** (same kind, normalized payload, effective
  timeout and submitting surface — SW-029); any difference is
  `409 {"ok": false, "error": "idempotency_conflict", …}` (SW-004/029).
- `kind` must be an allowlisted, currently available task kind; payload schemas are
  enforced per kind (e.g. echo: `message` 1..10000, optional `repeat` 1..100).

Job shape:
```json
{"id": "job_89c54f4b7de34cb7be49b9dbfdf63bb7", "kind": "echo", "state": "completed",
 "payload": {"message": "echo proof via browser", "repeat": 2},
 "result": {"echo": "echo proof via browser", "repeat": 2,
            "output": "echo proof via browser\necho proof via browser", "chars": 45},
 "error": null, "attempts": 1, "max_attempts": 3, "timeout_seconds": 15.0,
 "requires_approval": false, "source": "html-form", "idempotency_key": null,
 "created_at": "…", "started_at": "…", "finished_at": "…", "cancel_requested": false}
```
The approval token is never serialized.

### `GET /api/jobs/{id}`
Job plus chronological `events[]` (`created`, `claimed`, `retry-scheduled`,
`cancel-requested`, `approved`, `denied`, `finished-*`, `requeued-after-restart`).

### `POST /api/jobs/{id}/cancel` (JSON or empty body, CSRF)
`200` with updated job, or `409` if the job is already terminal.

### Built-in task kinds

| Kind | Payload | Result | Default timeout |
| --- | --- | --- | --- |
| `echo` | `message` (1..10000), `repeat` (1..100, default 1) | `{echo, repeat, output, chars}` | 15 s |
| `transform` | `text` (1..20000), `operation` ∈ reverse, upper, lower, title, word_count, char_count, sort_lines, rot13 | `{operation, input_chars, output}` | 15 s |
| `delay` | `seconds` (0..120, default 2), optional `label` | `{slept_seconds, label}` | 130 s |
| `diagnostic_fail` | optional `message` | always fails (bounded retries → `failed`) | 15 s |
| `ollama.generate` | `model`, `prompt` (≤8000), optional `system`, `options` | `{model, response, done, total_duration_ns, eval_count}` | 120 s — requires adapter enabled **and** human PIN approval (bound, expiring, single-use) |

`timeout_seconds` may override per job, clamped to `[1, 600]` (config min/max).

## Laboratory

| Endpoint | CSRF | Purpose |
| --- | --- | --- |
| `POST /lab/form-post` (form: `name?`, `message`) | field | standard HTML POST experiment → `303 /lab/posted/{id}` |
| `POST /lab/json-post` (JSON `{"message": …}`) | header | JS JSON POST experiment; echoes received bytes, returns `stored_message_id` |
| `POST /lab/messages` (form: `content`) | field | persistent message → acknowledgment page |
| `POST /lab/counter` (form) | field | increments durable counter → result page with previous → current |
| `POST /lab/challenge/issue` (form) | field | issues unique challenge → `303 /lab/challenge/{id}` (nonce on page) |
| `POST /lab/challenge/solve` (form: `challenge_id`, `nonce`) | field | on match stores a 32-hex server result; mismatches are marked `failed` |
| `GET /api/lab/challenge/{id}` | — | status, nonce, and `server_result` once solved |
| `GET /lab/session` | — | session persistence experiment (visits counter, retained/new verdict) |
| `GET /lab/audio/test-tone.wav` | — | bundled tone, `audio/wav` |
| `GET /api/lab/evidence?limit=200&kind=…` | — | timestamped communication evidence |
| `GET /api/audit?limit=200&actor=…` | — | durable audit trail |

## Adapters

### `GET /api/adapters`
Registered adapters with cached status and contributed capabilities.

### `POST /api/adapters/{name}/check` (CSRF)
Runs the read-only health probe. `{"ok": true, "adapter": "ollama",
"status": {"health": "healthy|unreachable|disabled|unchecked|error", "detail": {…},
"checked_at": "…"}}`.

## HTML pages

`/` Overview · `/lab` Laboratory · `/lab/evidence` Evidence viewer · `/capabilities`
Directory · `/tasks` (+`/tasks/{id}`) Queue · `/results` Results · `/adapters`
Adapters · `/permissions` Permissions · `/activity` Activity log · `/settings`
Settings · `/docs` Documentation · `/docs/skill` SKILL.md (plain text).

Administrative POST actions (CSRF + approval PIN; disabled while no PIN exists;
audited with precise actor attribution): `/approvals/{job_id}`
(`action=approve|deny` + `pin`; bound to the job's payload hash, expires with the
request, single-use), `/settings/pin` (**first** PIN requires the out-of-band setup
token from the operator's private `setup-token.txt` file — `setup_token` field; later
changes require the current PIN), `/settings/ollama` (enabling requires the PIN;
disabling is CSRF-only), `/settings/sessions/{reference}/revoke` (use the non-secret reference from the Permissions page, not a session cookie),
`/settings/evidence/clear` (requires typing `ERASE`), `/tasks/{id}/cancel`
(job ids validated strictly), `/lab/tasks/create`, `/adapters/ollama/check`.
