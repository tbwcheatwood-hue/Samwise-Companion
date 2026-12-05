"""Security primitives: sessions, CSRF, request validation, PINs, audit.

Threat model for this proof-of-concept: the only intended clients are a human
on the same machine and the Samwise Dot driving that machine's authorized
browser. Localhost alone is NOT treated as authentication — every unsafe
(POST) request must (a) arrive from a trusted Host/Origin, (b) carry a CSRF
token bound to a server-side session, and (c) respect the operation
allowlist. Human authorization for sensitive actions is gated behind a PIN
that only a human should know; while the PIN is unset, sensitive operations
stay disabled by design.

SW-001 (v0.1.1): the PIN itself can no longer be created through the browser
alone. Bootstrap requires a **setup token** that the server writes to
``<data dir>/setup-token.txt`` (private) and never prints —
an out-of-band channel the browsing agent cannot read (there is no endpoint
that serves it). Once the initial PIN is set the token is consumed; later PIN
changes require the current PIN. Enabling a privilege-granting adapter
in the UI requires the PIN; the setup token only bootstraps that PIN. Approval requests
are bound to a specific job, its canonical payload hash and an expiry, and
are single-use.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from typing import Any

from samwise_companion.config import (TRUSTED_HOSTNAMES, Settings, SettingsError,
                                      _exclusive_write, _plain_file)
from samwise_companion.db import Database, iso_in, utcnow_iso

SETUP_TOKEN_FILE = "setup-token.txt"

# ---------------------------------------------------------------------------
# Audit + evidence records
# ---------------------------------------------------------------------------

def audit(
    db: Database,
    *,
    actor: str,
    action: str,
    path: str | None = None,
    status: int | None = None,
    detail: str | dict[str, Any] | None = None,
) -> None:
    """Append a durable audit record. Never raises into the request path, but a
    failed write is VISIBLE (SW-044): it is logged and counted on /api/health
    via the diagnostics module instead of disappearing."""
    try:
        if isinstance(detail, (dict, list)):
            detail = json_dumps(detail)
        db.execute(
            "INSERT INTO audit_log(created_at, actor, action, path, status, detail) "
            "VALUES(?,?,?,?,?,?)",
            (utcnow_iso(), actor, action, path, status, detail),
        )
    except Exception as exc:  # diagnostics must not break request flow, but must be visible
        from samwise_companion.diagnostics import record_failure

        record_failure("audit_write_failures", exc)


def add_evidence(
    db: Database,
    *,
    kind: str,
    method: str,
    path: str,
    origin: str | None = None,
    user_agent: str | None = None,
    session_id: str | None = None,
    status: int | None = None,
    detail: str | dict[str, Any] | None = None,
) -> int:
    """Record timestamped communication evidence for the lab viewer."""
    try:
        if isinstance(detail, (dict, list)):
            detail = json_dumps(detail)
        cur = db.execute(
            "INSERT INTO lab_evidence(created_at, kind, method, path, origin, user_agent, "
            "session_id, status, detail) VALUES(?,?,?,?,?,?,?,?,?)",
            (utcnow_iso(), kind, method, path, origin, user_agent, session_id, status, detail),
        )
    except Exception as exc:  # SW-024: visible, never silent
        from samwise_companion.diagnostics import record_failure

        record_failure("evidence_write_failures", exc)
        raise
    return int(cur.lastrowid or 0)


def json_dumps(payload: Any) -> str:
    """Canonical JSON for fingerprints, records and storage."""
    import json

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_fingerprint(kind: str, payload: dict[str, Any]) -> str:
    """Stable hash of (kind, canonical payload) — the idempotency binding (SW-004)."""
    canonical = json_dumps({"kind": kind, "payload": payload})
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Host / Origin validation
# ---------------------------------------------------------------------------

def header_hostname(host_header: str | None) -> str | None:
    """Extract the lowercase hostname from a Host header (IPv6-aware)."""
    if not host_header:
        return None
    header = host_header.strip().lower()
    if header.startswith("["):  # [::1]:8787
        return header.split("]", 1)[0].lstrip("[") or None
    if header.count(":") == 1:  # host:port (IPv4 or name)
        header = header.rsplit(":", 1)[0]
    return header or None


def host_is_trusted(host_header: str | None, settings: Settings) -> bool:
    """Strict Host validation: only loopback names, and only our own port.

    Accepts ``127.0.0.1``, ``localhost``, optionally ``:port`` (must equal the
    configured port). Anything else — including a
    malformed port or a different port (DNS-rebinding style) — is rejected.
    """
    raw = (host_header or "").strip().lower()
    return any(raw == f"{h}:{settings.port}" or (settings.port == 80 and raw == h)
               for h in TRUSTED_HOSTNAMES)


def origin_is_trusted(origin: str | None, settings: Settings) -> bool:
    """Accept only exact same-application origins (scheme://loopback:port).

    SW-041: the WHOLE function is defensive — urlsplit and the ``.port``
    property both raise ValueError on malformed input (e.g. ports out of range,
    ``host:port:extra``), which used to escape as HTTP 500. Any malformed Origin
    is simply untrusted.
    """
    if not isinstance(origin, str):
        return False
    candidates = set(settings.trusted_origins)
    if settings.port == 80:
        candidates.update("http://" + h for h in TRUSTED_HOSTNAMES)
    return origin.lower() in candidates


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SessionRecord:
    id: str
    csrf_token: str
    visits: int
    created_at: str
    last_seen_at: str
    expires_at: str
    kind: str
    label: str | None

    @classmethod
    def from_row(cls, row) -> "SessionRecord":
        return cls(
            id=row["id"],
            csrf_token=row["csrf_token"],
            visits=int(row["visits"]),
            created_at=row["created_at"],
            last_seen_at=row["last_seen_at"],
            expires_at=row["expires_at"],
            kind=row["kind"],
            label=row["label"],
        )


def new_session(db: Database, settings: Settings, *, label: str | None = None) -> SessionRecord:
    """Create a fresh browser session bound to a random CSRF token.

    The active-session table is capped (``session_max_active``): the oldest
    sessions beyond the cap are removed so cookieless clients looping against
    the server cannot grow the table without bound (SW-013).
    """
    sid = "sws_" + secrets.token_urlsafe(24)
    csrf = secrets.token_urlsafe(24)
    with db.transaction() as conn:
        now = utcnow_iso()
        row = conn.execute(
            "INSERT INTO sessions(id, kind, label, csrf_token, visits, created_at, last_seen_at, expires_at) "
            "VALUES(?,?,?,?,0,?,?,?) RETURNING *",
            (sid, "browser", label, csrf, now, now, iso_in(settings.session_ttl_seconds)),
        ).fetchone()
        conn.execute(
            "DELETE FROM sessions WHERE id IN (SELECT id FROM sessions WHERE id<>? "
            "ORDER BY last_seen_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
            (sid, settings.session_max_active - 1),
        )
    return SessionRecord.from_row(row)


def peek_session(db: Database, settings: Settings, session_id: str | None) -> SessionRecord | None:
    """Read-only session lookup for logging paths (SW-025).

    Unlike :func:`get_session` this NEVER mutates the session row: logging
    (evidence/audit) on GET requests must not slide the session expiry window
    or count as activity. Returns None for missing/expired sessions without
    deleting them (deletion stays the sweeper's job).
    """
    if not session_id:
        return None
    row = db.query_one("SELECT * FROM sessions WHERE id = ?", (session_id,))
    if row is None:
        return None
    if row["expires_at"] <= utcnow_iso():
        return None
    return SessionRecord.from_row(row)


def get_session(db: Database, settings: Settings, session_id: str | None) -> SessionRecord | None:
    """Return a live session, sliding its expiry window forward."""
    if not session_id:
        return None
    # Check live status at the writer decision, not on a pre-update snapshot.
    # Expired rows are removed by the sweeper.
    row = db.query_one(
        "UPDATE sessions SET last_seen_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now'), "
        "expires_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now',?) "
        "WHERE id=? AND julianday(expires_at)>julianday('now') RETURNING *",
        (f"+{settings.session_ttl_seconds} seconds", session_id),
    )
    return SessionRecord.from_row(row) if row is not None else None


def bump_visits(db: Database, session_id: str) -> int:
    """Increment the visit counter (session-persistence experiment)."""
    row = db.query_one(
        "UPDATE sessions SET visits = visits + 1 WHERE id = ? RETURNING visits", (session_id,)
    )
    return int(row["visits"]) if row else 0


def delete_session(db: Database, session_id: str) -> bool:
    cur = db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    return bool(cur.rowcount)


def purge_expired_sessions(db: Database) -> int:
    cur = db.execute("DELETE FROM sessions WHERE expires_at <= ?", (utcnow_iso(),))
    return int(cur.rowcount or 0)


def set_session_cookie(response, session_id: str, settings: Settings) -> None:
    """Attach the session cookie.

    ``Secure`` is intentionally omitted: the app is plain HTTP on loopback and
    several local clients (curl, httpx) would otherwise drop the cookie. All
    other hardening applies — HttpOnly, SameSite=Strict, path-scoped, expiring.
    """
    response.set_cookie(
        settings.session_cookie,
        session_id,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response, settings: Settings) -> None:
    response.delete_cookie(settings.session_cookie, path="/")


def csrf_matches(session: SessionRecord, presented: str | None) -> bool:
    return isinstance(presented, str) and presented.isascii() and hmac.compare_digest(
        session.csrf_token, presented)


def session_reference(session_id: str) -> str:
    """Public revocation handle, distinct from the bearer cookie."""
    return hashlib.sha256(session_id.encode("ascii")).hexdigest()


# ---------------------------------------------------------------------------
# Human approval PIN + independent setup token (SW-001)
# ---------------------------------------------------------------------------

_PBKDF2_ITERATIONS = 120_000

def hash_pin(pin: str) -> str:
    """Salted PBKDF2-SHA256. Format: pbkdf2_sha256$<iter>$<salt>$<hash>."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored: str | None) -> bool:
    if not stored or not pin:
        return False
    try:
        scheme, iterations, salt_hex, hash_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def approvals_ready(db: Database) -> bool:
    """True once a human has set an approval PIN."""
    return bool(db.get_meta("approval_pin_hash"))


def ensure_setup_token(db: Database, settings: Settings) -> str | None:
    """Create (or reuse) the out-of-band setup token while no PIN exists.

    The token is written to ``<data dir>/setup-token.txt`` with 0600
    permissions and its SHA-256 hash is stored in ``meta``. The HTTP surface
    never reveals it; a browser agent has no file access, so it cannot
    bootstrap approval credentials (SW-001). Returns the token, or ``None``
    when a PIN is already configured (any leftover token is destroyed).
    """
    with db.transaction():
        if approvals_ready(db):
            consume_setup_token(db, settings)
            return None
        token_file = settings.resolved_data_dir / SETUP_TOKEN_FILE
        if _plain_file(token_file, private=True):
            if token_file.stat().st_size <= 128:
                token = token_file.read_text(encoding="ascii").strip()
                if verify_setup_token(db, settings, token):
                    return token
            raise SettingsError("setup token and database disagree; see RUNTIME-013.md")
        # A missing token may be replaced by restarting before PIN setup; a
        # crash leaving a file without a committed hash fails closed on reuse.
        token = "swsetup_" + secrets.token_urlsafe(24)
        _exclusive_write(token_file, token + "\n")
        db.set_meta("setup_token_hash", hashlib.sha256(token.encode("ascii")).hexdigest())
        return token


def verify_setup_token(db: Database, settings: Settings, presented: str | None) -> bool:
    """Constant-time check of a presented setup token (file and hash must agree)."""
    if not presented or not presented.isascii() or approvals_ready(db):
        return False
    stored_hash = db.get_meta("setup_token_hash")
    if not stored_hash:
        return False
    token_file = settings.resolved_data_dir / SETUP_TOKEN_FILE
    if not _plain_file(token_file, private=True) or token_file.stat().st_size > 128:
        return False
    try:
        on_disk = token_file.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return False
    if not hmac.compare_digest(on_disk, presented.strip()):
        return False
    presented_hash = hashlib.sha256(presented.strip().encode("utf-8")).hexdigest()
    return hmac.compare_digest(presented_hash, stored_hash)


def consume_setup_token(db: Database, settings: Settings) -> None:
    """Invalidate the setup token (called after the initial PIN is set)."""
    db.execute("DELETE FROM meta WHERE key = 'setup_token_hash'")
    token_file = settings.resolved_data_dir / SETUP_TOKEN_FILE
    if _plain_file(token_file, private=True):
        token_file.unlink()


# ---------------------------------------------------------------------------
# Challenge-response helper
# ---------------------------------------------------------------------------

def compute_challenge_response(db: Database, nonce: str) -> str:
    """Deterministic server-side result bound to this installation's secret."""
    server_secret = db.get_meta("server_secret") or ""
    return hmac.new(server_secret.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def new_challenge(db: Database) -> dict[str, str]:
    """Issue a unique random challenge; returns id + nonce."""
    challenge_id = "chal_" + uuid.uuid4().hex[:12]
    nonce = secrets.token_urlsafe(16)
    db.execute(
        "INSERT INTO challenges(id, nonce, status, issued_at) VALUES(?,?,'issued',?)",
        (challenge_id, nonce, utcnow_iso()),
    )
    return {"challenge_id": challenge_id, "nonce": nonce}
