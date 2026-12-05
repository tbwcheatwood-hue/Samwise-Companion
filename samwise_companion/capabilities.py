"""Machine-readable capability directory.

The directory is the contract between Samwise Companion and browser-based
agents (and humans): every capability the app exposes, its method, path,
CSRF requirement and availability. Read-only GETs are public; anything unsafe
requires a session CSRF token. Entries marked ``available: false`` exist in
the interface but are currently disabled by policy (e.g. adapter off) — they
are shown so agents can see *why* an operation is refused, and are never
accepted by the server while disabled.
"""

from __future__ import annotations

from typing import Any

from samwise_companion.version import APP_NAME, APP_VENDOR, SCHEMA_VERSION, __version__


def build_capability_directory(
    settings,
    registry,
    adapters,
    *,
    ollama_enabled: bool,
) -> dict[str, Any]:
    task_kinds = []
    for spec in registry.list():
        task_kinds.append({
            "kind": spec.kind,
            "title": spec.title,
            "description": spec.description,
            "available": spec.is_enabled(),
            "requires_approval": spec.requires_approval,
            "default_timeout_seconds": spec.default_timeout_seconds,
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "app": {
            "name": APP_NAME,
            "vendor": APP_VENDOR,
            "version": __version__,
            "binding": f"http://127.0.0.1:{settings.port}",
            "local_only": True,
        },
        "session_model": {
            "how_to": "GET any HTML page (e.g. /) to receive a session cookie, "
                      "then read <meta name=\"csrf-token\"> from that page and "
                      "send it with every unsafe request "
                      "(X-CSRF-Token header for JSON, csrf_token field for forms).",
            "cookie": settings.session_cookie,
        },
        "capabilities": [
            {
                "id": "health.read",
                "method": "GET",
                "path": "/api/health",
                "csrf": False,
                "available": True,
                "verified": "unverified by Dot for Companion; the historical observation was a direct Ollama GET",
                "description": "Application health, version and live job counters.",
            },
            {
                "id": "version.read",
                "method": "GET",
                "path": "/api/version",
                "csrf": False,
                "available": True,
                "verified": "unverified by Dot for Companion",
                "description": "Minimal {app, vendor, version} document.",
            },
            {
                "id": "capabilities.read",
                "method": "GET",
                "path": "/api/capabilities",
                "csrf": False,
                "available": True,
                "description": "This directory.",
            },
            {
                "id": "messages.list",
                "method": "GET",
                "path": "/api/messages",
                "csrf": False,
                "available": True,
                "description": "Persistent messages submitted through the lab (read).",
            },
            {
                "id": "messages.create",
                "method": "POST",
                "path": "/api/messages",
                "csrf": True,
                "available": True,
                "verified": "unverified (requires the Dot to POST; this is the point of the lab)",
                "encoding": "application/json",
                "body": {"content": "string 1..4000 (required)", "channel": "string 1..64 (optional)"},
                "description": "Persist a message. Proves browser JSON POST + session persistence.",
            },
            {
                "id": "jobs.list",
                "method": "GET",
                "path": "/api/jobs",
                "csrf": False,
                "available": True,
                "query": {"state": "queued|running|completed|failed|cancelled|pending-approval",
                          "kind": "task kind", "limit": "1..500"},
                "description": "List jobs with optional filters.",
            },
            {
                "id": "jobs.create",
                "method": "POST",
                "path": "/api/jobs",
                "csrf": True,
                "available": True,
                "encoding": "application/json",
                "body": {"kind": "one of task_kinds[].kind (available only)",
                         "payload": "object per the task spec",
                         "idempotency_key": "string 6..128 (optional, deduplicates)",
                         "timeout_seconds": "number within task bounds (optional)"},
                "description": "Create a durable job. Idempotency keys make retries safe.",
            },
            {
                "id": "jobs.read",
                "method": "GET",
                "path": "/api/jobs/{id}",
                "csrf": False,
                "available": True,
                "description": "Job status, result, error and event history.",
            },
            {
                "id": "jobs.cancel",
                "method": "POST",
                "path": "/api/jobs/{id}/cancel",
                "csrf": True,
                "available": True,
                "description": "Request cancellation of a queued/running/pending job.",
            },
            {
                "id": "lab.form_post",
                "method": "POST",
                "path": "/lab/form-post",
                "csrf": True,
                "encoding": "application/x-www-form-urlencoded",
                "available": True,
                "verified": "unverified (explicit experiment)",
                "body": {"name": "string <=100 (optional)", "message": "string 1..2000 (required)",
                         "csrf_token": "hidden field from the page"},
                "description": "Standard HTML form POST experiment (no JavaScript required).",
            },
            {
                "id": "lab.json_post",
                "method": "POST",
                "path": "/lab/json-post",
                "csrf": True,
                "encoding": "application/json",
                "available": True,
                "verified": "unverified (explicit experiment)",
                "body": {"message": "string 1..2000"},
                "description": "JavaScript JSON POST experiment; response echoed for evidence.",
            },
            {
                "id": "lab.counter.increment",
                "method": "POST",
                "path": "/lab/counter",
                "csrf": True,
                "encoding": "application/x-www-form-urlencoded",
                "available": True,
                "description": "Increment a persistent counter; proves repeated durable writes.",
            },
            {
                "id": "lab.challenge.issue",
                "method": "POST",
                "path": "/lab/challenge/issue",
                "csrf": True,
                "available": True,
                "description": "Generate a unique random challenge (id + nonce).",
            },
            {
                "id": "lab.challenge.solve",
                "method": "POST",
                "path": "/lab/challenge/solve",
                "csrf": True,
                "available": True,
                "body": {"challenge_id": "id returned by issue", "nonce": "nonce you read from the challenge page"},
                "description": "Submit the nonce you read; on match the server stores a unique result.",
            },
            {
                "id": "lab.challenge.read",
                "method": "GET",
                "path": "/api/lab/challenge/{id}",
                "csrf": False,
                "available": True,
                "description": "Retrieve challenge status and the server-generated result once solved.",
            },
            {
                "id": "lab.session.read",
                "method": "GET",
                "path": "/lab/session",
                "csrf": False,
                "available": True,
                "description": "HTML page showing whether the browser retained its session cookie.",
            },
            {
                "id": "lab.audio.play",
                "method": "GET",
                "path": "/lab/audio/test-tone.wav",
                "csrf": False,
                "available": True,
                "verified": "unverified (audio playback by the Dot is an explicit experiment)",
                "description": "Bundled test tone (audio/wav). Playback success is judged by a human ear.",
            },
            {
                "id": "lab.evidence.read",
                "method": "GET",
                "path": "/api/lab/evidence",
                "csrf": False,
                "available": True,
                "description": "Timestamped communication evidence records.",
            },
            {
                "id": "audit.read",
                "method": "GET",
                "path": "/api/audit",
                "csrf": False,
                "available": True,
                "description": "Durable audit trail (security-relevant events).",
            },
            {
                "id": "adapters.list",
                "method": "GET",
                "path": "/api/adapters",
                "csrf": False,
                "available": True,
                "description": "Registered application adapters with cached status.",
            },
            {
                "id": "adapters.check",
                "method": "POST",
                "path": "/api/adapters/{name}/check",
                "csrf": True,
                "available": True,
                "description": "Run the read-only health probe for an adapter.",
            },
            {
                "id": "ollama.generate.job",
                "method": "POST",
                "path": "/api/jobs (kind=ollama.generate)",
                "csrf": True,
                "available": ollama_enabled,
                "requires": "adapter enabled + per-job human PIN approval",
                "description": "Approved inference through the Ollama adapter.",
            },
        ],
        "task_kinds": task_kinds,
        "never_allowed": [
            "arbitrary URL fetching",
            "arbitrary file access",
            "shell execution",
            "model downloads",
            "changes to other applications",
            "self-approval of sensitive operations",
        ],
    }
