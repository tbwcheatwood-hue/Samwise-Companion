# Roadmap — Samwise Companion

Platform and evidence scope: Windows is primary, Ubuntu secondary. POSIX modes refer only to Ubuntu; Windows uses filesystem ACLs. The corrective report and current qualification logs supersede prior developer claims. No actual Samwise Dot or real Ollama inference was used in this qualification.

Direction of travel after v0.1.0. Every step stays local-first: loopback binding,
no paid services, no new AI models bundled, no changes to other applications.

## v0.2 — Real-Dot qualification follow-through

- Carry over the v0.1.1 corrective work: run the Part C gate with the real Dot on
  the locked stack, then consider a shared multi-process concurrency
  limiter and hash-pinned wheels (`--require-hashes`) once a stable vendoring
  target exists.

- Run the Part C release-gate procedure with the actual Samwise Dot; record outcomes
  in `docs/ACCEPTANCE.md` and promote the honest ledger on the Overview from
  "unverified" to measured results.
- Adapt to what the Dot's browser actually supports: if cookies do not persist,
  evaluate a token-in-URL session mode (still CSRF-defended); if JS POST fails,
  rely on the no-JS form workflow (already the primary path).
- Skill auto-detection: serve a `/.well-known/skill-manifest.json` if a manifest
  convention emerges, so the Dot can discover capabilities without manual loading.

## v0.3 — Job engine hardening

- Out-of-process worker option (same SQLite queue) so a stuck job cannot stall the
  dashboard process; lease/heartbeat protocol for multi-worker claims.
- Scheduled jobs (run-at/cron) and simple job chains (output of one feeds the next).
- Result retention policy (prune completed jobs after N days, audited).
- Streaming progress: optional progress events per job, surfaced via the existing
  meta-refresh + JS polling (no websockets needed for the browser-only transport).

## v0.4 — Adapter expansion (one at a time, each behind the existing
enabled-flag + approval gates)

- **Kayock Voice adapter** — expose TTS/ASR capabilities as approved jobs (e.g.
  generate a WAV result that the human can play; the Dot never autoplays anything).
- **External memory adapter** — append-only local notes/knowledge store with
  explicit allowlisted read/write job kinds; every write human-auditable.
- **Knowledge management adapter** — indexed local documents (read-only query jobs
  first, write paths only after approval design review).
- **Project tracking adapter** — structured tasks/milestones in a separate SQLite
  schema, exposed through the same capability-directory contract.
- **Optional MCP support** — expose a small MCP server whose tools are exactly the
  capability-directory entries, so MCP-capable Dots can use the same allowlist;
  tools that require approval keep the PIN gate.

## v0.5 — Security maturity

- Move audit/evidence to append-only files with hash chaining (tamper-evident),
  optionally shipped off-machine.
- Per-session rate limits and a lockout counter for PIN attempts.
- Optional token-bound sessions (DPoP-style) if the Dot's browser supports
  WebCrypto, to bind CSRF defense to client-held keys.
- TLS reverse-proxy deployment guide for the (discouraged) case where the dashboard
  must be reachable beyond loopback — default remains 127.0.0.1 only.

## v1.0 — Production qualification (only after the gate passes)

- Multi-month soak with the real Dot: crash recovery drills, restart storms,
  concurrent Dot + human sessions.
- Packaging as a Debian/Ubuntu package with proper postinst (still user-service,
  still localhost-only).
- Compatibility matrix across Chromium/Firefox versions the Dot may use.
- A published, versioned capability contract (`schema_version` ≥ 2) with explicit
  deprecation policy, so skills written against v0.1 keep working.

## Non-goals (standing)

- No public internet exposure, no multi-tenant auth systems, no paid APIs, no
  bundled AI models, no silent capability creep: every new operation enters the
  allowlist, the capability directory, and (if sensitive) the approval gate.
