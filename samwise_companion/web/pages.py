"""Server-rendered HTML pages — the human + agent dashboard.

The core workflow (navigate, read, submit forms, follow redirects, read
results) works with JavaScript disabled. JS is a progressive enhancement
(JSON POST experiment, live job polling).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from samwise_companion.jobs.engine import AdapterDisabledError, ApprovalError, PayloadError
from samwise_companion.security import (audit, consume_setup_token, delete_session, hash_pin,
                                        session_reference, verify_pin, verify_setup_token)
from samwise_companion.web.deps import error_response, page_response, require_csrf

router = APIRouter()

SKILL_FILE = Path(__file__).resolve().parents[2] / "skill" / "SKILL.md"


def _state(request: Request):
    return request.app.state.companion


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return f"{n:.1f} GiB"


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

@router.get("/")
async def overview(request: Request):
    s = _state(request)
    db = s.db
    counts = db.job_state_counts()
    evidence = db.query_all("SELECT * FROM lab_evidence ORDER BY id DESC LIMIT 5")
    return page_response(
        request, s.templates, db, s.settings, "overview.html",
        job_counts=counts,
        messages_total=db.table_count("messages"),
        evidence_total=db.table_count("lab_evidence"),
        challenges_total=db.table_count("challenges"),
        recent_evidence=[dict(r) for r in evidence],
        adapters=[{"name": a.name, "title": a.title,
                   "health": a.status().health.value,
                   "enabled": s.ollama_enabled_fn() if a.name == "ollama" else True}
                  for a in s.adapters.all()],
    )


@router.get("/healthz")
async def healthz():
    return PlainTextResponse("ok")


@router.get("/capabilities")
async def capabilities_page(request: Request):
    from samwise_companion.capabilities import build_capability_directory

    s = _state(request)
    directory = build_capability_directory(
        s.settings, s.registry, s.adapters, ollama_enabled=s.ollama_enabled_fn()
    )
    return page_response(request, s.templates, s.db, s.settings, "capabilities.html",
                         directory=directory)


# ---------------------------------------------------------------------------
# Task Queue + Results
# ---------------------------------------------------------------------------

@router.get("/tasks")
async def task_queue(request: Request, state: str | None = None, job_id: str | None = None):
    s = _state(request)
    if job_id:  # the Laboratory "look up job" form lands here
        candidate = job_id.strip()
        # SW-015: job ids are plain identifiers; anything else is rejected
        # rather than reflected into a redirect Location.
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", candidate):
            return error_response(request, s.templates, s.db, s.settings, status_code=400,
                                  title="Invalid job id",
                                  message="Job ids look like job_<hex>. Please check the id.",
                                  back_href="/tasks")
        return RedirectResponse(f"/tasks/{candidate}", status_code=303)
    if state and state not in ("queued", "running", "completed", "failed",
                               "cancelled", "pending-approval"):
        state = None
    rows = s.engine.list(state=state, limit=100)
    specs = [{"kind": sp.kind, "title": sp.title, "description": sp.description,
              "requires_approval": sp.requires_approval, "available": sp.is_enabled(),
              "default_timeout_seconds": sp.default_timeout_seconds}
             for sp in s.registry.list()]
    return page_response(
        request, s.templates, s.db, s.settings, "tasks.html",
        jobs=[s.engine.to_dict(r) for r in rows],
        specs=specs, filter_state=state or "",
        counts=s.db.job_state_counts(),
    )


@router.get("/tasks/{job_id}")
async def task_detail(request: Request, job_id: str):
    s = _state(request)
    row = s.engine.get(job_id)
    if row is None:
        return error_response(request, s.templates, s.db, s.settings, status_code=404,
                              title="Unknown job", message=f"No job with id {job_id}.",
                              back_href="/tasks")
    return page_response(
        request, s.templates, s.db, s.settings, "task_detail.html",
        job=s.engine.to_dict(row),
        events=[dict(e) for e in s.engine.events(job_id)],
        is_active=row["state"] in ("queued", "running", "pending-approval"),
    )


@router.post("/tasks/{job_id}/cancel")
async def task_cancel_form(request: Request, job_id: str):
    s = _state(request)
    await require_csrf(request, s.db, s.settings)
    ok, message = s.engine.request_cancel(job_id)
    if not ok:
        return error_response(request, s.templates, s.db, s.settings, status_code=409,
                              title="Cancel refused", message=f"Job {job_id}: {message}.",
                              back_href=f"/tasks/{job_id}")
    return RedirectResponse(f"/tasks/{job_id}", status_code=303)


@router.get("/results")
async def results_page(request: Request):
    s = _state(request)
    completed = s.engine.list(state="completed", limit=50)
    failed = s.engine.list(state="failed", limit=50)
    return page_response(
        request, s.templates, s.db, s.settings, "results.html",
        completed=[s.engine.to_dict(r) for r in completed],
        failed=[s.engine.to_dict(r) for r in failed],
    )


@router.get("/voice")
async def voice_page(request: Request):
    s = _state(request)
    health = await s.voice.health()
    try:
        voices, discovery_error = await s.voice.voices(), ""
    except Exception as exc:
        voices, discovery_error = [], str(exc)
    return page_response(request, s.templates, s.db, s.settings, "voice.html",
                         health=health, voices=voices, discovery_error=discovery_error,
                         cfg=s.settings)


@router.post("/voice/speak")
async def voice_speak(request: Request):
    s = _state(request)
    session = await require_csrf(request, s.db, s.settings)
    form = await request.form()
    text, voice = str(form.get("text", "")), str(form.get("voice", ""))
    play = str(form.get("play", "")).lower() in {"1", "true", "on", "yes"}
    key = str(form.get("idempotency_key", "")).strip() or None
    try:
        row, _ = s.engine.submit("speech", {"text": text, "voice": voice, "play": play},
                                 idempotency_key=key, source="form", session_id=session.id[:16])
    except (PayloadError, AdapterDisabledError) as exc:
        return error_response(request, s.templates, s.db, s.settings, status_code=422,
                              title="Speech request refused", message=str(exc), back_href="/voice")
    return RedirectResponse(f"/tasks/{row['id']}", status_code=303)


@router.post("/voice/stop")
async def voice_stop(request: Request):
    s = _state(request)
    session = await require_csrf(request, s.db, s.settings)
    row, _ = s.engine.submit("speech_stop", {}, source="form", session_id=session.id[:16])
    return RedirectResponse(f"/tasks/{row['id']}", status_code=303)


# ---------------------------------------------------------------------------
# Application Adapters
# ---------------------------------------------------------------------------

@router.get("/adapters")
async def adapters_page(request: Request):
    s = _state(request)
    ollama_status = s.ollama.status()
    models: list[str] = []
    models_error = ""
    if s.ollama_enabled_fn() and ollama_status.health.value == "healthy":
        try:
            models = await s.ollama.list_models()
        except Exception as exc:
            models_error = str(exc)
    return page_response(
        request, s.templates, s.db, s.settings, "adapters.html",
        adapters=s.adapters.to_dict(),
        ollama_enabled=s.ollama_enabled_fn(),
        ollama_status=ollama_status.to_dict(),
        ollama_models=models,
        models_error=models_error,
        cfg=s.settings,
    )


@router.post("/adapters/ollama/check")
async def adapters_check_form(request: Request):
    s = _state(request)
    await require_csrf(request, s.db, s.settings)
    status = await s.ollama.check_health()
    audit(s.db, actor="session", action="adapter.ollama.check",
          detail=status.to_dict())
    return RedirectResponse("/adapters", status_code=303)


# ---------------------------------------------------------------------------
# Permissions (allowlist, approvals, sessions)
# ---------------------------------------------------------------------------

@router.get("/permissions")
async def permissions_page(request: Request):
    s = _state(request)
    db = s.db
    pending_rows = db.query_all(
        "SELECT * FROM jobs WHERE state = 'pending-approval' ORDER BY created_at")
    sessions = db.query_all(
        "SELECT id, kind, label, visits, created_at, last_seen_at, expires_at FROM sessions "
        "ORDER BY last_seen_at DESC LIMIT 25"
    )
    approvals_enabled = s.engine.approvals_enabled()
    return page_response(
        request, s.templates, db, s.settings, "permissions.html",
        pending=[s.engine.to_dict_with_approval(r) for r in pending_rows],
        sessions=[{**dict(r), "id": session_reference(r["id"])} for r in sessions],
        approvals_enabled=approvals_enabled,
    )


@router.post("/approvals/{job_id}")
async def approval_action(request: Request, job_id: str):
    """Human-only release of a sensitive job, gated by the approval PIN.

    An automated browser agent cannot approve its own request while no PIN is
    configured (approvals are hard-disabled), and after that only a client
    that actually knows the PIN can release jobs. The PIN is never stored in
    plaintext and never echoed.
    """
    s = _state(request)
    db = s.db
    await require_csrf(request, db, s.settings)
    form = await request.form()
    action = str(form.get("action", "")).strip().lower()
    pin = str(form.get("pin", ""))
    try:
        if action == "approve":
            s.engine.approve(job_id, pin)
        elif action == "deny":
            s.engine.deny(job_id, pin)
        else:
            return error_response(request, s.templates, db, s.settings, status_code=422,
                                  title="Unknown action", message="action must be approve or deny.",
                                  back_href="/permissions")
    except ApprovalError as exc:
        return error_response(request, s.templates, db, s.settings, status_code=403,
                              title="Approval refused", message=str(exc),
                              back_href="/permissions")
    # The engine owns the decision audit. Middleware separately records the
    # HTTP request; another decision here would double-count a single action.
    return RedirectResponse("/permissions", status_code=303)


# ---------------------------------------------------------------------------
# Activity Log
# ---------------------------------------------------------------------------

@router.get("/activity")
async def activity_page(request: Request, actor: str | None = None):
    s = _state(request)
    sql = "SELECT * FROM audit_log"
    params: list = []
    if actor:
        sql += " WHERE actor LIKE ?"
        params.append(f"%{actor}%")
    sql += " ORDER BY id DESC LIMIT 200"
    rows = s.db.query_all(sql, tuple(params))
    return page_response(request, s.templates, s.db, s.settings, "activity.html",
                         entries=[dict(r) for r in rows], filter_actor=actor or "")


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@router.get("/settings")
async def settings_page(request: Request):
    s = _state(request)
    db = s.db
    pin_set = bool(db.get_meta("approval_pin_hash"))
    setup_pending = not pin_set and bool(db.get_meta("setup_token_hash"))
    db_size = os.path.getsize(s.settings.db_path) if s.settings.db_path.exists() else 0
    active_sessions = int(db.scalar("SELECT COUNT(*) FROM sessions") or 0)
    specs = [{"kind": sp.kind, "title": sp.title,
              "requires_approval": sp.requires_approval,
              "default_timeout_seconds": sp.default_timeout_seconds}
             for sp in s.registry.list()]
    return page_response(
        request, s.templates, db, s.settings, "settings.html",
        pin_set=pin_set,
        setup_pending=setup_pending,
        setup_token_path=str(s.settings.resolved_data_dir / "setup-token.txt"),
        cfg=s.settings,
        db_size=_fmt_bytes(db_size),
        active_sessions=active_sessions,
        specs=specs,
    )


@router.post("/settings/pin")
async def settings_pin(request: Request):
    """Set or change the human approval PIN (stored as PBKDF2 hash only).

    SW-001: creating the FIRST PIN requires the out-of-band setup token
    (written only to the private data directory at startup) — a browser
    session does not provide it, so it cannot bootstrap its own
    approval credentials. Later changes require the current PIN.
    """
    s = _state(request)
    db = s.db
    await require_csrf(request, db, s.settings)
    form = await request.form()
    new_pin = str(form.get("new_pin", ""))
    confirm = str(form.get("confirm", ""))
    current_hash = db.get_meta("approval_pin_hash")
    first_set = not current_hash
    if current_hash:
        current_pin = str(form.get("current_pin", ""))
        if not verify_pin(current_pin, current_hash):
            audit(db, actor="reject", action="settings.pin_change", status=403,
                  detail="wrong current PIN")
            return error_response(request, s.templates, db, s.settings, status_code=403,
                                  title="Wrong current PIN",
                                  message="The current approval PIN did not match.",
                                  back_href="/settings")
    else:
        setup_token = str(form.get("setup_token", ""))
        if not verify_setup_token(db, s.settings, setup_token):
            audit(db, actor="reject", action="settings.pin_create", status=403,
                  detail="missing or invalid setup token")
            return error_response(request, s.templates, db, s.settings, status_code=403,
                                  title="Setup token required",
                                  message="Creating the first approval PIN requires the "
                                          "setup token stored in the private data directory "
                                          "(<data dir>/setup-token.txt). A browser session "
                                          "cannot bootstrap approval credentials.",
                                  back_href="/settings")
    if len(new_pin) < 4:
        return error_response(request, s.templates, db, s.settings, status_code=422,
                              title="PIN too short",
                              message="The approval PIN must be at least 4 characters.",
                              back_href="/settings")
    if new_pin != confirm:
        return error_response(request, s.templates, db, s.settings, status_code=422,
                              title="PIN mismatch",
                              message="The new PIN and its confirmation do not match.",
                              back_href="/settings")
    replacement = hash_pin(new_pin)
    with db.transaction():
        if db.get_meta("approval_pin_hash") != current_hash or (
                first_set and not verify_setup_token(db, s.settings, setup_token)):
            return error_response(request, s.templates, db, s.settings, status_code=409,
                                  title="Credential changed", message="Reload Settings and retry.")
        db.set_meta("approval_pin_hash", replacement)
        consume_setup_token(db, s.settings)
    audit(db, actor="human (setup token verified)" if first_set else "human (PIN verified)",
          action="settings.pin_set",
          detail="approval PIN set/changed; setup token consumed; "
                 "sensitive operations may now be approved by the human")
    return RedirectResponse("/permissions", status_code=303)


@router.post("/settings/ollama")
async def settings_ollama(request: Request):
    """Enabling requires independent authorization; reducing privilege needs CSRF."""
    s = _state(request)
    db = s.db
    await require_csrf(request, db, s.settings)
    form = await request.form()
    from samwise_companion.config import SettingsError, parse_strict_bool
    try:
        enable = parse_strict_bool(form.get("enabled", ""), "enabled")
    except SettingsError:
        return error_response(request, s.templates, db, s.settings, status_code=422,
                              title="Invalid policy", message="Specify enabled or disabled.")
    with db.transaction():
        if enable:
            denied = _require_admin_pin(request, db, s.settings, s.templates, form, action="settings.ollama_enable")
            if denied is not None:
                return denied
        db.set_meta("adapters.ollama.enabled", "1" if enable else "0")
    # Reset cached status so the UI reflects the new policy immediately.
    from samwise_companion.adapters.base import AdapterHealth, AdapterStatus

    s.ollama._record(AdapterStatus(health=AdapterHealth.DISABLED if not enable
                                   else AdapterHealth.UNCHECKED,
                                   detail={"reason": "policy changed; re-run the health check"}))
    # SW-043: attribution reflects what was actually verified — enabling was
    # PIN-gated above; disabling is a CSRF-authenticated privilege reduction.
    audit(db, actor="human (PIN verified)" if enable else "session (CSRF)",
          action="settings.ollama_toggle", detail={"enabled": enable})
    return RedirectResponse("/adapters", status_code=303)


def _require_admin_pin(request: Request, db, settings, templates, form, *, action: str):
    """SW-039/SW-040: administrative actions need genuinely independent human
    authorization — the approval PIN. While no human has established one, these
    operations stay disabled (fail closed). Returns an error response or None."""
    pin = str(form.get("pin", ""))
    current_hash = db.get_meta("approval_pin_hash")
    if not current_hash:
        audit(db, actor="reject", action=action, status=403,
              detail="admin operation refused: no approval PIN exists, so independent "
                     "human authorization cannot be established")
        return error_response(request, templates, db, settings, status_code=403,
                              title="Administrator authorization unavailable",
                              message="This administrative operation requires the human "
                                      "approval PIN, and no PIN has been established yet "
                                      "(the agent-controllable browser cannot create one). "
                                      "Set the approval PIN first (Settings → Approval PIN).",
                              back_href="/settings")
    from samwise_companion.security import verify_pin

    if not verify_pin(pin, current_hash):
        audit(db, actor="reject", action=action, status=403,
              detail="missing or wrong approval PIN")
        return error_response(request, templates, db, settings, status_code=403,
                              title="Approval PIN required",
                              message="Confirm this administrative action with the human "
                                      "approval PIN.",
                              back_href="/settings")
    return None


@router.post("/settings/sessions/{session_id}/revoke")
async def revoke_session(request: Request, session_id: str):
    s = _state(request)
    db = s.db
    session = await require_csrf(request, db, s.settings)
    form = await request.form()
    with db.transaction():
        denied = _require_admin_pin(request, db, s.settings, s.templates, form, action="settings.session_revoke")
        if denied is not None:
            return denied
        target = next((r["id"] for r in db.query_all("SELECT id FROM sessions")
                       if session_reference(r["id"]) == session_id), None)
        deleted = delete_session(db, target) if target is not None else False
    # SW-043: the identity claim is exactly what was verified — a PIN-holder.
    audit(db, actor="human (PIN verified)", action="settings.session_revoke",
          detail={"deleted": deleted})
    response = RedirectResponse("/permissions", status_code=303)
    if target == session.id:
        from samwise_companion.security import clear_session_cookie

        clear_session_cookie(response, s.settings)
    return response


@router.post("/settings/evidence/clear")
async def clear_evidence(request: Request):
    s = _state(request)
    db = s.db
    await require_csrf(request, db, s.settings)
    form = await request.form()
    confirm = str(form.get("confirm", "")).strip().upper()
    if confirm != "ERASE":
        return error_response(request, s.templates, db, s.settings, status_code=422,
                              title="Confirmation required",
                              message="Type ERASE to confirm removal of all lab evidence.",
                              back_href="/settings")
    with db.transaction():
        denied = _require_admin_pin(request, db, s.settings, s.templates, form, action="settings.evidence_clear")
        if denied is not None:
            return denied
        db.execute("DELETE FROM lab_evidence")
    audit(db, actor="human (PIN verified)", action="settings.evidence_cleared",
          detail="all lab evidence removed")
    return RedirectResponse("/lab/evidence", status_code=303)


# ---------------------------------------------------------------------------
# Documentation
# ---------------------------------------------------------------------------

@router.get("/docs")
async def docs_page(request: Request):
    s = _state(request)
    skill_text = ""
    if SKILL_FILE.is_file():
        skill_text = SKILL_FILE.read_text(encoding="utf-8")
    return page_response(
        request, s.templates, s.db, s.settings, "docs.html",
        skill_text=skill_text,
    )


@router.get("/docs/skill")
async def docs_skill_download(request: Request):
    if not SKILL_FILE.is_file():
        return PlainTextResponse("SKILL.md not found in this installation\n", status_code=404)
    return PlainTextResponse(SKILL_FILE.read_text(encoding="utf-8"), media_type="text/plain")
