# Known Limitations — Samwise Companion 0.2.0

- Audible playback cannot be made exactly-once across arbitrary OS/process
  crashes. Recovery suppresses replay and records an uncertain outcome.
- `speech_stop` controls local Windows playback only. Kayock Voice does not
  expose remote synthesis cancellation.
- Automated playback completion and human-confirmed audibility are separate
  facts. The application never infers the latter.

Platform and evidence scope: Windows is primary, Ubuntu secondary. POSIX modes refer only to Ubuntu; Windows uses filesystem ACLs. Actual attended Dot speech acceptance is recorded in `RELEASE-0.2.0.md`; real Ollama inference was not qualified.

The stable acceptance proves attended browser-mediated speech submission and playback. It does not prove unattended speech, microphone integration, wake-word handling, continuous live conversation, or exactly-once delivery across every possible OS failure. The provider identifier `father_fox` was selectable but sounded like Adam during acceptance; it is documented as an observed mapping, not qualified as a distinct voice.

Read this before trusting anything the release appears to promise.

## Integration limitations (the honest core)

1. **Nothing browser-side is proven for the real Dot yet.** The previous developer reported that the Dot fetched Ollama's `/api/version` through its
   authorized browser, and it loaded an existing local skill. HTML form submission,
   JSON POST, session/cookie persistence, audio playback and unattended access are
   implemented and automated-browser-tested, but **unverified with the actual Dot** —
   that is the whole point of the Laboratory and `docs/ACCEPTANCE.md` Part C.
2. **Direct terminal networking is blocked in the field** and is not a supported
   transport. If the Dot's browser is more restricted than assumed (e.g. no cookies
   across navigations, no JS, form submission disabled), some experiments will fail —
   that failure is a genuine result, recorded as evidence, not a bug to mask.
3. **Audio "success" requires a human ear.** Serving the WAV is verifiable; whether
   the Dot's host actually plays audio is not observable by the server. Playback is
   optional and does not block the integration gate.
4. **The challenge-response experiment proves communication, not identity.** Any
   client with a session can solve a challenge. It demonstrates a read→submit→result
   round trip with unique values; it is not an authentication mechanism.

## Security limitations

5. **Localhost + CSRF + PIN is not a full authentication system.** Any local process
   could open `http://127.0.0.1:8787/`. The controls raise the bar (session-bound
   CSRF, Host/Origin checks, allowlists, audit) but a determined local process with
   browser access shares the same trust domain as the Dot. Do not run this release on
   a machine with untrusted local users.
6. **PIN entry is observable** by whatever controls the browser at that moment. The
   approval design assumes the human enters the PIN while the agent is not driving
   the browser. Unattended human authorization is explicitly out of scope; while no
   PIN is set, sensitive operations stay hard-disabled.
7. **`Secure` cookie flag is omitted** because the service is plain HTTP on loopback
   and local CLI clients would drop `Secure` cookies. The loopback bind is the
   boundary; if you front the app with a TLS proxy, add the flag deliberately.
8. **Audit/evidence records are stored in the same database** as operational data.
   A sufficiently privileged local attacker could alter them. For tamper-evident
   logging, ship the tables to external storage (roadmap).

## Engineering limitations

9. **One SQLite writer at a time.** Each worker process has its own connection.
   Windows spawn tests exercise concurrent local processes; SQLite serializes writes.
   These results are not a load benchmark or a network-filesystem qualification.
10. **Job executors are in-process with lease-based recovery (SW-003).** A
    `SIGKILL` mid-run leaves the job running until its lease expires (default 30 s,
    renewed by heartbeats), then it is reclaimed by any live worker. Leases are
    cooperative: fencing prevents stale database outcomes, not duplication of a
    side effect already started before interruption. There is no managed worker pool.
11. **`asyncio.wait_for` cancellation is cooperative at checkpoints**; executors that
    never await cannot be interrupted mid-CPU-work. All built-in executors checkpoint.
12. **No pagination beyond `limit` (≤500)** on list endpoints; the UI caps at 100–200
    rows. Fine for PoC volumes.
13. **Ollama inference is untested against a real model** in this release (no model
    is assumed installed; the adapter path is covered by a mock transport and the
    failure paths by controlled connection errors). First real use should be one small approved job.
    Enabling the adapter now requires the human approval PIN (SW-001).
14. **Schema v2 migrates v1 in place** (lease/fingerprint columns +
    `approval_requests`); a newer database is refused rather than silently
    mishandled. See `UPGRADING.md` for rollback of the additive migration.
15. **i18n** — English only.

## Explicit non-goals in this release

- No authentication/permission changes to any existing application (including the
  Dot's own apps and Ollama).
- No model downloads, no bundled models, no additional AI services.
- No public network exposure of any kind; no tunnels; no CDN dependencies.
- No implementations of Kayock Voice, external memory, knowledge management,
  project tracking, or MCP — interfaces only (see `docs/ROADMAP.md`).
