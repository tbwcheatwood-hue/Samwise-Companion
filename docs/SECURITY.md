# Security Documentation — Samwise Companion 0.2.0

Platform and evidence scope: Windows is primary, Ubuntu secondary. POSIX modes refer only to Ubuntu; Windows uses filesystem ACLs. Actual attended Dot speech acceptance is recorded in `RELEASE-0.2.0.md`; real Ollama inference and unattended conversational operation were not qualified.

## 1. Threat model

Intended clients: (a) a human on the same machine and (b) the Samwise Dot driving
that machine's authorized browser. Everything else is treated as hostile, including
other processes on the machine, other browser tabs, other sites, and anything on the
network. **Localhost is never treated as authentication** — it is a network boundary,
not an identity.

Primary risks addressed:

| Risk | Mitigation |
| --- | --- |
| Remote access to the dashboard | binding hard-refused to anything but `127.0.0.1` (config raises `SettingsError`), strict Host header validation on every request |
| DNS rebinding (`evil.com` → 127.0.0.1) | Host must be `127.0.0.1`/`localhost` with exactly the configured port; anything else → 403 + audit |
| Cross-site POST from a malicious page | Origin allowlist (`http://127.0.0.1:<port>`, `http://localhost:<port>`) + `Sec-Fetch-Site: cross-site` rejection |
| CSRF on same-site posts | every unsafe request requires a CSRF token bound to a server-side session (HttpOnly, SameSite=Strict cookie) |
| An agent approving its own sensitive operations | sensitive jobs park in `pending-approval`; release requires the human approval PIN; while no PIN is set, approvals are hard-disabled and the approve form is not rendered |
| An agent erasing evidence or revoking sessions (SW-039/040) | evidence clearing and session revocation are PIN-gated administrative actions; while no PIN exists they are disabled; audited as `human (PIN verified)` or `reject` |
| An agent creating its own approval credentials (SW-001) | the FIRST PIN requires a private setup-token file, never served over HTTP or logged; adapter enabling in the browser requires a PIN; approval requests are bound to the job's payload hash, expire, and are single-use |
| Credential/secret leakage | there are local credentials: session cookies, CSRF values, the bootstrap secret and PIN hash. Treat the database and backups as sensitive. No paid-service credentials are required. |
| Oversized/malformed input | 256 KiB body limit (413), strict per-capability schemas (400/422), bounded JSON parsing |
| Arbitrary URL fetching | no endpoint accepts a URL; the only outbound client is the Ollama adapter, whose base URL is validated at config load to be loopback and whose paths are fixed constants |
| Arbitrary file access / shell execution | no such capability exists in the codebase; static files are served from the package directory only |
| Model downloads | the adapter never calls `/api/pull`; inference validates the model against discovery results |
| Modifying other applications | the app performs no writes outside its own 0700 data directory and never touches system state |
| Silent tampering | every mutating request (accepted or rejected) and every job state transition writes durable audit records; lab communications write evidence records |

## 2. Sessions and CSRF

- `GET` of any HTML page issues `samwise_session` (24 chars entropy) with a
  server-side row holding a separate CSRF token, visit counter and sliding 7-day
  expiry.
- Cookie: `HttpOnly`, `SameSite=Strict`, path `/`. `Secure` is intentionally omitted
  because the service is plain HTTP on loopback and local CLI clients (curl, httpx)
  would otherwise drop the cookie; the boundary is the loopback bind, not TLS.
- Token delivery: `X-CSRF-Token` header (JSON) or `csrf_token` hidden field (forms),
  compared in constant time against the session row. Failures → 403 + audit.
- Revocation: Permissions page lists sessions; revoking deletes the row (its CSRF
  trust dies instantly). Revoking your own session also clears the cookie.

## 3. Operation allowlist

The complete operation set is machine-readable at `/api/capabilities`. Concretely:
read-only GETs for status/data; CSRF-protected POSTs for lab experiments, message and
job creation, cancellation, adapter checks; human-gated release for
approval-requiring job kinds; and an explicit `never_allowed` list (arbitrary URL
fetching, arbitrary file access, shell execution, model downloads, changes to other
applications, self-approval). Unknown task kinds are refused with the allowlist in
the error message. Disabled capabilities (e.g. Ollama while disabled) return 403 with
the reason rather than silently vanishing.

## 4. Human approval design (SW-001)

- **Bootstrap**: with no PIN configured, the server publishes a random setup token
  only in `<data dir>/setup-token.txt` (private ACL on Windows; 0600 on Ubuntu). The
  Settings page requires it for the FIRST PIN; the token is consumed (file deleted,
  hash cleared) and replays are refused. No endpoint returns the token — a browser
  agent cannot bootstrap credentials.
- **Elevation**: enabling the Ollama adapter (granting inference capability)
  requires the PIN; disabling does not.

- Sensitive kinds declare `requires_approval`; such jobs start in `pending-approval`
  and are executed only after `engine.approve(job_id, pin)` verifies the PIN.
- The PIN is set/changed by a human on the Settings page (current PIN required for
  changes), stored as `pbkdf2_sha256$120000$salt$hash`, never displayed, never
  logged.
- **No PIN configured → approvals disabled by construction**: `approve()` raises,
  the POST endpoint returns 403, and the Permissions page renders no approve form.
  A fully-automated browser agent can therefore never release its own request while
  no human has intervened.
- Every approval decision (granted/denied/rejected-PIN) is audited with the job id.

Honest limitation: once a human sets a PIN and later types it into the browser on
that machine, anything that can read the page DOM at that moment could observe the
entry. The design assumes the human approves (and enters the setup token / sets the
PIN) while the agent is not driving the browser; unattended approval is explicitly
out of scope for this release.

## 5. Filesystem and process hardening

- Only a newly created data directory or a private directory with a valid path-bound receipt can be initialized. A file named `samwise.db` is not ownership evidence. Windows checks the owner and DACL and refuses unsupported grants/reparse points; there is no attempt to repair ACLs on an existing directory.
- Advisory results for the current pins are in `qualification/advisory-final.log`. A scan cannot establish that the stack is free of vulnerabilities. Supply your own per-platform wheelhouse (`SAMWISE_WHEELHOUSE`) for offline setup; wheels are not bundled.
- systemd unit (optional) adds `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`,
  `RestrictSUIDSGID`.
- The HTTP surface cannot run arbitrary commands. The installer uses a child process to install pinned packages into its own virtual environment.
- Logging avoids echoing payload contents beyond short truncations; message content
  is stored intentionally (it is the experiment data) but never includes secrets the
  client did not choose to store.

## 6. Audit and evidence

Two database-backed diagnostic streams (not tamper-evident):

- **audit_log** — security events: accepted/rejected POSTs (actor = session prefix),
  CSRF failures, Host/Origin rejections, job lifecycle transitions, adapter checks,
  approvals, PIN changes, session revocations, evidence clearing. Never cleared from
  the UI.
- **lab_evidence** — timestamped communication records for the Integration
  Laboratory (health/version/capability reads, form posts, JSON posts, counter,
  challenge issue/solve/read, session visits, audio serving, job create/read/cancel).
  Clearing requires a valid PIN, session CSRF and typing `ERASE` on Settings (audited).

## 7. What is NOT provided (by design)

- No authentication system, multi-user model, or external identity provider.
- No HTTPS/TLS (loopback only; TLS adds nothing within one machine's memory bus).
- No external account or API key. Local bootstrap secrets and cookies are credentials.
- No CORS (same-origin only), no OpenAPI/Swagger UI (CDN dependency; the capability
  directory + docs/API.md are the contract).
- No writes outside the data directory; no reads of user files; no network egress
  except the optional loopback Ollama calls.
