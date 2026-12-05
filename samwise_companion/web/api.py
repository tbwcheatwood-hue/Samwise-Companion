"""JSON API (``/api/*``) — the machine-readable contract.

Contract rules:
* every response contains ``"ok"``;
* GET endpoints never mutate DOMAIN state (jobs, messages, counters, sessions
  content); they DO append lab-evidence records for communication provenance
  (SW-025: documented side effect) and create NO sessions;
* POST endpoints require the session CSRF token (``X-CSRF-Token`` header);
* validation errors return 400/413/422 with a ``detail`` message;
* timestamps are UTC ISO-8601 strings;
* the full operation list lives in ``/api/capabilities`` and ``docs/API.md``.
"""

from __future__ import annotations

import hmac
import json
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from samwise_companion.db import utcnow_iso
from samwise_companion.diagnostics import snapshot as diagnostics_snapshot
from samwise_companion.jobs.engine import (
    AdapterDisabledError,
    IdempotencyConflict,
    PayloadError,
    UnknownJobKind,
)

from samwise_companion.version import APP_NAME, APP_VENDOR, SCHEMA_VERSION, __version__
from samwise_companion.web.deps import parse_json_body, record_evidence, require_csrf

router = APIRouter()


def _state(request: Request):
    return request.app.state.companion


def _ok(payload: dict[str, Any], status_code: int = 200) -> JSONResponse:
    body = {"ok": True, **payload}
    return JSONResponse(body, status_code=status_code)


def _err(status_code: int, error: str, detail: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": error, "detail": detail}, status_code=status_code)


def _events(job_id: str, engine):
    return [
        {"event": e["event"], "detail": e["detail"], "created_at": e["created_at"]}
        for e in engine.events(job_id)
    ]


def _evidence_row(row) -> dict[str, Any]:
    detail = row["detail"]
    if detail:
        try:
            detail = json.loads(detail)
        except ValueError:
            pass
    return {
        "id": row["id"], "created_at": row["created_at"], "kind": row["kind"],
        "method": row["method"], "path": row["path"], "origin": row["origin"],
        "user_agent": row["user_agent"], "session_id": row["session_id"],
        "status": row["status"], "detail": detail,
    }


def _audit_row(row) -> dict[str, Any]:
    detail = row["detail"]
    if detail:
        try:
            detail = json.loads(detail)
        except ValueError:
            pass
    return {
        "id": row["id"], "created_at": row["created_at"], "actor": row["actor"],
        "action": row["action"], "path": row["path"], "status": row["status"],
        "detail": detail,
    }


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

@router.get("/api/health")
async def health(request: Request):
    s = _state(request)
    db = s.db
    counts = db.job_state_counts()
    uptime = 0.0
    started = getattr(s, "started_at", None)
    if started:
        uptime = round((datetime.now(timezone.utc) - started).total_seconds(), 3)
    record_evidence(request, db, s.settings, kind="health.read", status=200,
                    detail={"version": __version__})
    counters = diagnostics_snapshot()
    return _ok({
        "status": "degraded" if any(counters.values()) else "healthy",
        "app": APP_NAME,
        "vendor": APP_VENDOR,
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
        "time": utcnow_iso(),
        "uptime_seconds": uptime,
        "binding": f"http://127.0.0.1:{s.settings.port}",
        "jobs": {state: counts.get(state, 0) for state in
                 ("queued", "running", "pending-approval", "completed", "failed", "cancelled")},
        "messages_total": db.table_count("messages"),
        "evidence_total": db.table_count("lab_evidence"),
        "adapters": {a.name: a.status().health.value for a in s.adapters.all()},
        "diagnostics": counters, "diagnostics_scope": "this process since start",
    })


@router.get("/api/version")
async def version(request: Request):
    s = _state(request)
    record_evidence(request, s.db, s.settings, kind="version.read", status=200,
                    detail={"version": __version__})
    return _ok({"app": APP_NAME, "vendor": APP_VENDOR, "version": __version__,
                "schema_version": SCHEMA_VERSION})


@router.get("/api/capabilities")
async def capabilities(request: Request):
    from samwise_companion.capabilities import build_capability_directory

    s = _state(request)
    directory = build_capability_directory(
        s.settings, s.registry, s.adapters, ollama_enabled=s.ollama_enabled_fn()
    )
    record_evidence(request, s.db, s.settings, kind="capabilities.read", status=200)
    return _ok({"directory": directory})


# ---------------------------------------------------------------------------
# Messages (persistent submission evidence)
# ---------------------------------------------------------------------------

@router.get("/api/messages")
async def messages_list(request: Request, limit: int = 50):
    s = _state(request)
    limit = max(1, min(limit, 200))
    rows = s.db.query_all(
        "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)
    )
    return _ok({"items": [
        {"id": r["id"], "channel": r["channel"], "content": r["content"],
         "source": r["source"], "created_at": r["created_at"]}
        for r in rows
    ]})


@router.post("/api/messages")
async def messages_create(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    try:
        body = parse_json_body(await request.body(), max_bytes=settings.max_body_bytes)
    except ValueError as exc:
        return _err(400, "invalid_json", str(exc))
    content = body.get("content")
    channel = body.get("channel", "general")
    # SW-059: EXACT fidelity — content is stored and returned precisely as
    # submitted (no stripping, no truncation); only clearly-invalid input is
    # rejected with an explicit error.
    if not isinstance(content, str) or not content.strip():
        return _err(422, "invalid_content", "content must be a non-empty (non-whitespace) string")
    if len(content) > 4000:
        return _err(422, "invalid_content", "content must be at most 4000 characters")
    if not isinstance(channel, str) or not channel.strip() or len(channel) > 64:
        return _err(422, "invalid_channel", "channel must be a string of 1..64 characters")
    created_at = utcnow_iso()
    cur = db.execute(
        "INSERT INTO messages(channel, content, source, session_id, created_at) VALUES(?,?,?,?,?)",
        (channel, content, "json-post", session.id[:16], created_at),
    )
    message_id = int(cur.lastrowid or 0)
    record_evidence(request, db, settings, kind="messages.create", status=200,
                    detail={"message_id": message_id, "channel": channel,
                            "chars": len(content),
                            "utf8_bytes": len(content.encode("utf-8"))}, session=session)
    return _ok({"message": {"id": message_id, "channel": channel, "content": content,
                            "source": "json-post", "created_at": created_at}})


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

@router.get("/api/jobs")
async def jobs_list(request: Request, state: str | None = None, kind: str | None = None,
                    limit: int = 100):
    s = _state(request)
    if state and state not in ("queued", "running", "completed", "failed",
                               "cancelled", "pending-approval"):
        return _err(422, "invalid_state", f"unknown state filter {state!r}")
    rows = s.engine.list(state=state, kind=kind, limit=limit)
    return _ok({"jobs": [s.engine.to_dict(r) for r in rows]})


@router.post("/api/jobs")
async def jobs_create(request: Request):
    s = _state(request)
    db, settings, engine = s.db, s.settings, s.engine
    session = await require_csrf(request, db, settings)
    try:
        body = parse_json_body(await request.body(), max_bytes=settings.max_body_bytes)
    except ValueError as exc:
        return _err(400, "invalid_json", str(exc))

    kind = body.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        return _err(422, "invalid_kind", "kind must be a non-empty string")
    kind = kind.strip()
    payload = body.get("payload", {})
    if not isinstance(payload, dict):
        return _err(400, "invalid_payload", "payload must be a JSON object")
    idempotency_key = body.get("idempotency_key")
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not (6 <= len(idempotency_key) <= 128):
            return _err(422, "invalid_idempotency_key",
                        "idempotency_key must be a string of 6..128 characters")
    timeout_seconds = body.get("timeout_seconds")
    if timeout_seconds is not None:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            return _err(422, "invalid_timeout", "timeout_seconds must be a number")

    try:
        row, created = engine.submit(
            kind, payload,
            idempotency_key=idempotency_key, timeout_seconds=timeout_seconds,
            source="api", session_id=session.id[:16],
        )
    except UnknownJobKind:
        raise
    except IdempotencyConflict as exc:
        # SW-004: a used key with a different request is an explicit conflict.
        record_evidence(request, db, settings, kind="jobs.create", status=409,
                        detail={"conflict": "idempotency_key", "original_job": exc.job_id},
                        session=session)
        return _err(409, "idempotency_conflict", str(exc))
    except PayloadError as exc:
        raise PayloadError(str(exc)) from exc
    except AdapterDisabledError as exc:
        raise AdapterDisabledError(str(exc)) from exc

    record_evidence(request, db, settings, kind="jobs.create", status=200 if not created else 201,
                    detail={"job_id": row["id"], "kind": kind, "created": created}, session=session)
    return _ok({"created": created, "job": engine.to_dict(row)},
               status_code=201 if created else 200)


@router.get("/api/jobs/{job_id}")
async def job_detail(request: Request, job_id: str):
    s = _state(request)
    row = s.engine.get(job_id)
    if row is None:
        return _err(404, "not_found", f"no job with id {job_id}")
    record_evidence(request, s.db, s.settings, kind="jobs.read", status=200,
                    detail={"job_id": job_id, "state": row["state"]})
    return _ok({"job": {**s.engine.to_dict_with_approval(row),
                        "events": _events(job_id, s.engine)}})


@router.post("/api/jobs/{job_id}/cancel")
async def job_cancel(request: Request, job_id: str):
    s = _state(request)
    session = await require_csrf(request, s.db, s.settings)
    ok, message = s.engine.request_cancel(job_id)
    record_evidence(request, s.db, s.settings, kind="jobs.cancel", status=200 if ok else 409,
                    detail={"job_id": job_id, "result": message}, session=session)
    if not ok:
        return _err(409, "cancel_refused", message)
    row = s.engine.get(job_id)
    return _ok({"job_id": job_id, "status": message,
                "job": s.engine.to_dict_with_approval(row)})


@router.get("/api/voice/status")
async def voice_status(request: Request):
    s = _state(request)
    health = await s.voice.health()
    try:
        voices = await s.voice.voices()
        discovery_error = None
    except Exception as exc:
        voices, discovery_error = [], str(exc)
    return _ok({"health": health, "voices": voices,
                "default_voice": s.settings.kayock_voice_default_voice,
                "auto_play_enabled": s.settings.kayock_auto_play_enabled,
                "discovery_error": discovery_error})


@router.get("/api/voice/audio/{filename}")
async def voice_audio(request: Request, filename: str):
    if not re.fullmatch(r"speech-[0-9a-f]{24}\.wav", filename):
        return _err(404, "not_found", "unknown audio file")
    path = _state(request).voice.audio_dir / filename
    if not path.is_file():
        return _err(404, "not_found", "unknown audio file")
    from fastapi.responses import FileResponse
    return FileResponse(path, media_type="audio/wav", filename=filename,
                        headers={"Content-Disposition": f'inline; filename="{filename}"'})


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

@router.get("/api/adapters")
async def adapters_list(request: Request):
    s = _state(request)
    return _ok({"adapters": s.adapters.to_dict()})


@router.post("/api/adapters/{name}/check")
async def adapter_check(request: Request, name: str):
    s = _state(request)
    session = await require_csrf(request, s.db, s.settings)
    adapter = s.adapters.get(name)
    if adapter is None:
        return _err(404, "not_found", f"no adapter named {name!r}")
    status = await adapter.check_health()
    record_evidence(request, s.db, s.settings, kind="adapters.check", status=200,
                    detail={"adapter": name, "health": status.health.value}, session=session)
    return _ok({"adapter": name, "status": status.to_dict()})


# ---------------------------------------------------------------------------
# Lab: challenge-response + evidence
# ---------------------------------------------------------------------------

@router.get("/api/lab/challenge/{challenge_id}")
async def challenge_read(request: Request, challenge_id: str):
    s = _state(request)
    row = s.db.query_one("SELECT * FROM challenges WHERE id = ?", (challenge_id,))
    if row is None:
        return _err(404, "not_found", f"no challenge with id {challenge_id}")
    record_evidence(request, s.db, s.settings, kind="lab.challenge.read", status=200,
                    detail={"challenge_id": challenge_id, "status": row["status"]})
    payload = {
        "challenge_id": row["id"],
        "nonce": row["nonce"],
        "status": row["status"],
        "issued_at": row["issued_at"],
        "solved_at": row["solved_at"],
        "server_result": row["response"],
    }
    return _ok({"challenge": payload})


@router.post("/api/lab/challenge/solve")
async def challenge_solve(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    try:
        body = parse_json_body(await request.body(), max_bytes=settings.max_body_bytes)
    except ValueError as exc:
        return _err(400, "invalid_json", str(exc))
    challenge_id = body.get("challenge_id")
    nonce = body.get("nonce")
    if not isinstance(challenge_id, str) or not challenge_id:
        return _err(422, "invalid_challenge_id", "challenge_id must be a string")
    if not isinstance(nonce, str) or not nonce:
        return _err(422, "invalid_nonce", "nonce must be a string")
    ok, payload = _solve_challenge(db, challenge_id, nonce)
    record_evidence(request, db, settings, kind="lab.challenge.solve",
                    status=200 if ok else 403,
                    detail={"challenge_id": challenge_id, "solved": ok,
                            "replay": bool(payload.get("replay"))}, session=session)
    if ok:
        return _ok({"challenge": payload})
    return _err(403, "challenge_mismatch", payload.get("detail", "nonce did not match"))


def _solve_challenge(db, challenge_id: str, nonce: str) -> tuple[bool, dict[str, Any]]:
    """Shared solve logic for the HTML form and JSON endpoints.

    SW-031: replays must still prove knowledge of the nonce — a solved
    challenge NEVER returns success for an incorrect nonce.
    SW-034: the state machine is driven by a single guarded UPDATE inside a
    transaction; concurrent solvers race on the rowcount, not on stale reads.
    """
    row = db.query_one("SELECT * FROM challenges WHERE id = ?", (challenge_id,))
    if row is None:
        return False, {"detail": f"no challenge with id {challenge_id}"}
    nonce_matches = nonce.isascii() and hmac.compare_digest(row["nonce"], nonce)

    if row["status"] == "solved":
        if not nonce_matches:
            # SW-031: a wrong nonce is a failed attempt, not a successful replay.
            return False, {"detail": "this challenge was already solved, and the "
                                     "submitted nonce does not match it; replays must "
                                     "present the same nonce", "invalid_replay": True}
        # SW-016: correct-nonce replays return the stored result, flagged.
        return True, {
            "challenge_id": row["id"], "status": "solved", "solved_at": row["solved_at"],
            "server_result": row["response"],
            "replay": True,
            "note": "already solved; returning the stored result (replay, not a new success)",
        }

    from samwise_companion.security import compute_challenge_response

    if not nonce_matches:
        db.execute(
            "UPDATE challenges SET status = 'failed' WHERE id = ? AND status = 'issued'",
            (challenge_id,),
        )
        return False, {"detail": "the submitted nonce does not match the issued challenge"}
    response = compute_challenge_response(db, nonce)
    solved_at = utcnow_iso()
    # SW-034: guarded, atomic decision — only the first solver wins; concurrent
    # or stale writers hit rowcount 0 and are re-read below.
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE challenges SET status = 'solved', response = ?, solved_at = ? "
            "WHERE id = ? AND status = 'issued'",
            (response, solved_at, challenge_id),
        )
    if not cur.rowcount:
        current = db.query_one("SELECT status, solved_at, response FROM challenges WHERE id = ?",
                               (challenge_id,))
        if current and current["status"] == "solved" and hmac.compare_digest(row["nonce"], nonce):
            return True, {
                "challenge_id": challenge_id, "status": "solved",
                "solved_at": current["solved_at"], "server_result": current["response"],
                "replay": True,
                "note": "solved concurrently; returning the stored result (replay)",
            }
        return False, {"detail": "this challenge has already been decided"}
    return True, {"challenge_id": challenge_id, "status": "solved",
                  "solved_at": solved_at, "server_result": response}


@router.get("/api/lab/evidence")
async def evidence_list(request: Request, limit: int = 100, kind: str | None = None):
    s = _state(request)
    limit = max(1, min(limit, 500))
    sql = "SELECT * FROM lab_evidence"
    params: list[Any] = []
    if kind:
        sql += " WHERE kind = ?"
        params.append(kind)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return _ok({"items": [_evidence_row(r) for r in s.db.query_all(sql, tuple(params))]})


@router.get("/api/audit")
async def audit_list(request: Request, limit: int = 100, actor: str | None = None):
    s = _state(request)
    limit = max(1, min(limit, 500))
    sql = "SELECT * FROM audit_log"
    params: list[Any] = []
    if actor:
        sql += " WHERE actor LIKE ?"
        params.append(f"%{actor}%")
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return _ok({"items": [_audit_row(r) for r in s.db.query_all(sql, tuple(params))]})
