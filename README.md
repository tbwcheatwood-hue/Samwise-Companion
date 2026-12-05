<h1 align="center">Samwise Companion (by Kayock)</h1>

<p align="center">
  <strong>A loopback-only browser dashboard, persistent SQLite job queue, and Kayock Voice speech companion.</strong><br />
  Give a browser-mediated assistant real local capabilities on <code>127.0.0.1</code> — with zero tunnels, zero paid APIs, and strict human approval controls.
</p>

<p align="center">
  <img alt="Version 0.2.0" src="https://img.shields.io/badge/Version-0.2.0-10B981?labelColor=0F172A" />
  <a href="LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/License-MIT-F59E0B?labelColor=0F172A" /></a>
  <img alt="Python 3.13+" src="https://img.shields.io/badge/Python-3.13%2B-38BDF8?labelColor=0F172A" />
  <img alt="Binding 127.0.0.1 only" src="https://img.shields.io/badge/Network-127.0.0.1%20Loopback%20Only-6366F1?labelColor=0F172A" />
  <img alt="SQLite WAL" src="https://img.shields.io/badge/Storage-SQLite%20WAL-34D399?labelColor=0F172A" />
</p>

<p align="center">
  <a href="#whats-new-in-020">What's New in 0.2.0</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#visual-tour">Visual Tour</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#configuration--operation">Operation</a> ·
  <a href="#api--web-routes">API &amp; Routes</a> ·
  <a href="#testing--qualification">Testing</a>
</p>

<p align="center">
  <img src="docs/images/overview.png" alt="Samwise Companion Overview Dashboard" width="100%" />
  <br />
  <sub>Samwise Companion <code>0.2.0</code> Overview dashboard running on <code>127.0.0.1:8787</code> — showing live job counters, communication evidence, and adapter status.</sub>
</p>

---

## Overview

**Samwise Companion** is the local counterpart for the **Samwise** cloud reasoning assistant (the Dot). Instead of granting an assistant shell, filesystem, or raw network access, Samwise Companion exposes a tightly allowlisted FastAPI + Jinja2 web surface bound exclusively to `127.0.0.1` inside the browser the operator already authorizes.

- **Zero external dependencies at runtime:** No WSL, Docker, paid API, model download, or cloud account required.
- **Browser-first & JavaScript-optional:** Core dashboard workflows, forms, and evidence experiments render as semantic HTML without requiring JS (JavaScript adds convenience such as the JSON POST experiment).
- **Platform targets:** **Windows 11** is the primary qualified target; **Ubuntu Linux** is secondary.
- **Fail-closed defaults:** The optional local Ollama adapter and automatic Windows speaker playback are **disabled by default**.

### What's New in 0.2.0

Version `0.2.0` (`v0.2.0`) adds **Kayock Voice** integration on top of the durable SQLite job engine:

- **Voice service discovery & status** via `/voice` and `GET /api/voice/status` (defaults to `http://10.0.0.45:8768/v1`, provider voice `federation_computer`, model `tts-1`, WAV output).
- **Durable speech synthesis jobs** that generate validated WAV artifacts in the private per-user data directory for browser playback retrieval (`GET /api/voice/audio/{filename}`).
- **Crash-safe playback coordination** via SQLite `playback_operations` and opt-in native Windows speaker playback (`winsound.PlaySound`), ensuring idempotent retries never play twice and interrupted operations are marked `uncertain` rather than replayed automatically.
- **Actual Samwise Dot acceptance:** The real Dot independently discovered the live instance, submitted an attended speech job, completed native playback, and safely retried without duplicate playback (documented in [docs/RELEASE-0.2.0.md](docs/RELEASE-0.2.0.md)).

> [!IMPORTANT]
> **Qualification Scope:** `0.2.0` qualifies attended, browser-mediated speech on localhost. It does **not** qualify unattended speech, microphone input, wake-word handling, continuous live conversation, real Ollama inference, or a native Ubuntu systemd service lifecycle.

---

## Architecture

<p align="center">
  <img src="docs/images/architecture.svg" alt="Samwise Companion 0.2.0 Architecture" width="100%" />
  <br />
  <sub>End-to-end architecture: browser-only transport on <code>127.0.0.1:8787</code>, security boundary, durable SQLite WAL job engine, and local adapters.</sub>
</p>

### Core Modules

| Module | Responsibility |
| --- | --- |
| [`samwise_companion/version.py`](samwise_companion/version.py) | Single source of truth for `APP_ID`, `APP_NAME`, and PEP 440 `__version__` (`0.2.0`). |
| [`samwise_companion/config.py`](samwise_companion/config.py) | Authoritative config resolver (`args > SAMWISE_* env > settings.json > defaults`) with strict numeric/cross-field bounds and private `0700` data directory enforcement. |
| [`samwise_companion/db.py`](samwise_companion/db.py) | SQLite WAL wrapper (schema v2) with single-writer `RLock`, `BEGIN IMMEDIATE` transactions, idempotent migrations, and `playback_operations` coordination. |
| [`samwise_companion/security.py`](samwise_companion/security.py) | `HttpOnly` `SameSite=Strict` sessions, CSRF tokens, strict `Host`/`Origin` validation, PBKDF2 approval PIN, out-of-band `setup-token.txt`, HMAC challenges, and audit/evidence writers. |
| [`samwise_companion/jobs/engine.py`](samwise_companion/jobs/engine.py) | Durable job engine (`submit`, `claim`, `execute`, backoff `retry`, `cancel`, `timeout`, `recover`, `approve`) with worker lease heartbeats. |
| [`samwise_companion/jobs/tasks.py`](samwise_companion/jobs/tasks.py) | Deterministic built-in task specs (`echo`, `transform`, `delay`, `diagnostic_fail`) with strict payload schema validation. |
| [`samwise_companion/adapters/`](samwise_companion/adapters/) | `ApplicationAdapter` registry, Kayock Voice speech synthesis & playback adapter, and optional local Ollama adapter (disabled by default). |
| [`samwise_companion/web/`](samwise_companion/web/) | FastAPI app assembly, security middleware, Jinja2 server-rendered templates, JSON `/api/*` endpoints, and `/lab` Integration Laboratory. |

---

## Visual Tour

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/voice.png" alt="Kayock Voice Control Page" width="100%" />
      <p align="center"><strong>Kayock Voice Control (<code>/voice</code>)</strong><br /><sub>Service health, endpoint &amp; default voice discovery, speech synthesis submission, and local playback stop controls.</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/tasks.png" alt="Persistent SQLite Task Queue" width="100%" />
      <p align="center"><strong>Persistent Task Queue (<code>/tasks</code>)</strong><br /><sub>SQLite WAL-backed job queue showing state filters, attempt counts, timestamps, and idempotency-key submission.</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/integration-lab.png" alt="Integration Laboratory" width="100%" />
      <p align="center"><strong>Integration Laboratory (<code>/lab</code>)</strong><br /><sub>Phase 0 communication suite for proving health, HTML form POSTs, JS JSON POSTs, persistent messages, HMAC challenges, and audio playback.</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/capabilities.png" alt="Capability Directory" width="100%" />
      <p align="center"><strong>Capability Directory (<code>/capabilities</code>)</strong><br /><sub>Human-rendered contract matching <code>GET /api/capabilities</code>, listing methods, CSRF requirements, and verification status.</sub></p>
    </td>
  </tr>
</table>

---

## Key Features & Security Model

1. **Loopback-Only Surface (`127.0.0.1`):** Rejects non-loopback `Host` and `Origin` headers. Never exposed to LAN or public interfaces.
2. **Session & CSRF Hardening:** Read-only `GET` endpoints are public; every state-changing `POST` requires a valid `HttpOnly`, `SameSite=Strict` session cookie plus a CSRF token (`csrf_token` form field or `X-CSRF-Token` header).
3. **Out-of-Band Human Approval PIN:** Sensitive operations (such as approved inference jobs or clearing evidence) remain `pending-approval` until a human enters a PBKDF2-verified PIN on `/permissions`. Bootstrapping the first PIN requires the private `setup-token.txt` file on disk—never exposed to the browser UI.
4. **Durable SQLite WAL Job Engine:** Supports idempotency keys (returning `409 Conflict` on mismatched payloads), worker leases with heartbeat renewal, exponential backoff retries, timeout cancellation, and crash recovery.
5. **Release Integrity Verification:** Ships with [`MANIFEST.sha256`](MANIFEST.sha256) and [`tools/verify_release.py`](tools/verify_release.py) to verify every file's SHA-256 digest, exact file set, and shell script LF line endings before creating a virtual environment.

---

## Quick Start

### 1. Before Running (Verify Release Integrity)

Extract or clone into a **new, private per-user directory** on a local filesystem (never a network share, shared account, or cloud-synced folder). Run the manifest check **before** creating a virtual environment (`verify_release.py` rejects extra or modified files, including `venv/`):

```bash
python -I tools/verify_release.py
```

> [!NOTE]
> `0.2.0` is the canonical PEP 440 runtime/package version and `v0.2.0` is the Git tag and release label. A SHA-256 manifest detects differences; it is not a publisher signature.

### 2. Windows (PowerShell — Primary Target)

Requires 64-bit **CPython 3.13 or later** (measured on CPython **3.14.6** on Windows 11). Leave `%LOCALAPPDATA%\samwise-companion` absent for a fresh install—the installer deliberately refuses even an empty directory it did not create.

```powershell
.\install.ps1
.\run.ps1
```

Open **http://127.0.0.1:8787/** in a local browser. Press `Ctrl+C` in the terminal to stop cleanly.

```powershell
# Removal (retains data directory by default; see UPGRADING.md for backup/rollback/purge)
.\uninstall.ps1
```

### 3. Ubuntu / Linux (Secondary Target)

Requires `python3` with `python3 -m venv` support.

```bash
bash install.sh
bash run.sh
```

Open **http://127.0.0.1:8787/** in a local browser. Press `Ctrl+C` in the terminal to stop cleanly.

```bash
# Offline wheelhouse installation
bash install.sh --wheelhouse /absolute/local/wheels

# Preview optional systemd user unit (does not install a service)
bash install.sh --print-systemd-unit

# Removal (removes managed venv, preserves ~/.local/share/samwise-companion by default)
bash uninstall.sh
```

> [!CAUTION]
> Always start Samwise Companion in the foreground as an ordinary user—never elevated (`sudo` / Administrator). Stop the server with `Ctrl+C` and wait for shutdown before moving data or changing releases.

---

## Configuration & Operation

- **`SAMWISE_DATA_DIR`**: Overrides the private data directory (defaults: `%LOCALAPPDATA%\samwise-companion` on Windows, `~/.local/share/samwise-companion` on Linux). Use the same value for install, launch, and uninstall.
- **`SAMWISE_PORT`**: Selects the loopback port (default `8787`).
- **`settings.json`** (inside your private data directory):
  - `kayock_voice_url`: Defaults to `http://10.0.0.45:8768/v1`
  - `kayock_voice_default_voice`: Defaults to `federation_computer`
  - `kayock_voice_model`: Defaults to `tts-1`
  - `kayock_auto_play_enabled`: Defaults to `false` (set `true` only when automatic speaker output is explicitly desired)
  - Optional local Ollama adapter settings (`http://127.0.0.1:11434`, disabled by default)
- **Generated audio & backups:** Generated WAV files are retained temporarily under the private data directory. Stopping local playback via `/voice` does not cancel remote synthesis. SQLite runs in WAL mode—stop all workers before copying files or use SQLite's backup API.
- **Bootstrap & secrets:** Setup tokens (`setup-token.txt`) and approval PINs belong strictly to the human operator—never paste them into a chat, prompt, report, or issue.

---

## API & Web Routes

### Dashboard Pages

| Route | Purpose |
| --- | --- |
| `GET /` | Overview dashboard (live job counters, communication evidence, adapters) |
| `GET /voice` | Kayock Voice status, discovery, speech submission, and local stop controls |
| `GET /tasks`, `/tasks/{job_id}` | Persistent SQLite job queue, filtering, creation, and cancellation |
| `GET /results` | Completed job outputs and result viewer |
| `GET /lab` | Phase 0 Integration Laboratory (HTML & JS POST experiments, challenges, audio test) |
| `GET /capabilities` | Human-readable capability directory |
| `GET /adapters` | Adapter registry and read-only Ollama probe |
| `GET /permissions` | Human approval queue for pending sensitive operations |
| `GET /activity` | Timestamped audit and activity log |
| `GET /settings` | Approval PIN bootstrap/change, adapter settings, active session revocation |
| `GET /docs`, `/docs/skill` | Built-in documentation and Dot skill reference |

### Core JSON API (`/api/*`)

| Method | Endpoint | CSRF Required | Description |
| --- | --- | --- | --- |
| `GET` | `/api/health`, `/api/version` | No | Service health, version, and live job counters |
| `GET` | `/api/capabilities` | No | Machine-readable capability contract |
| `GET` / `POST` | `/api/messages` | `POST` only | List or persist loopback messages |
| `GET` / `POST` | `/api/jobs` | `POST` only | List or submit durable jobs (`echo`, `transform`, `delay`, `diagnostic_fail`, speech) |
| `GET` | `/api/jobs/{job_id}` | No | Inspect durable job status and result |
| `POST` | `/api/jobs/{job_id}/cancel` | Yes | Cancel a queued or running job |
| `GET` | `/api/voice/status` | No | Voice service health, discovered voices, default voice, and playback policy |
| `GET` | `/api/voice/audio/{filename}` | No | Retrieve retained WAV audio synthesized by a speech job |
| `GET` / `POST` | `/api/adapters`, `/api/adapters/{name}/check` | `POST` only | List adapters or run read-only health check |
| `GET` | `/api/lab/evidence`, `/api/audit` | No | Timestamped laboratory evidence and audit records |

See [docs/API.md](docs/API.md) for full request/response contracts and error codes.

---

## Testing & Qualification

Install development dependencies (`requirements-dev.txt`) into an isolated test environment:

```bash
# Verify strict test collection (307 tests)
python -m pytest --strict-config --strict-markers --collect-only

# Run ordered qualification suites
python tools/ordered_suite.py normal
python tools/ordered_suite.py reverse
python tools/ordered_suite.py random --seed 13073
```

Browser workflow qualification additionally requires Playwright and a Chromium-family executable (`python tools/browser_workflows.py --help` creates its own scratch instance and never touches an existing user directory).

---

## Documentation Index

- [docs/RELEASE-0.2.0.md](docs/RELEASE-0.2.0.md) — Stable gate decision, actual Samwise Dot acceptance record, and qualification boundaries
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Detailed system design, schema v2 model, and playback coordination
- [docs/API.md](docs/API.md) — Complete JSON API and form endpoint reference
- [docs/SECURITY.md](docs/SECURITY.md) — Threat model, loopback enforcement, CSRF, and PIN bootstrap
- [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) & [docs/ACCEPTANCE-VOICE-PROMPT.md](docs/ACCEPTANCE-VOICE-PROMPT.md) — Operator acceptance procedures
- [UPGRADING.md](UPGRADING.md) — Ownership, backup, rollback, and purge procedures
- [CHANGELOG.md](CHANGELOG.md) — Release history
- [skill/SKILL.md](skill/SKILL.md) — Samwise Dot capability skill guide

---

## License

Released under the [MIT License](LICENSE) — Copyright (c) 2026 kayock.
