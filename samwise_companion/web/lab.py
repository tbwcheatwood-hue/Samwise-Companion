"""Integration Laboratory routes (Phase 0).

Each experiment exists to produce *genuine* evidence about what the Samwise
Dot can do through its authorized browser. Nothing here simulates the Dot:
records are only created when a real client actually performs the request.

All lab mutations are standard HTML form POSTs (no JavaScript required) and
require the session CSRF token. JSON equivalents live in ``web/api.py``.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from samwise_companion.db import utcnow_iso
from samwise_companion.security import new_challenge
from samwise_companion.web.api import _solve_challenge
from samwise_companion.web.deps import (
    error_response,
    page_response,
    parse_json_body,
    record_evidence,
    require_csrf,
)

router = APIRouter()


def _state(request: Request):
    return request.app.state.companion


class FieldTooLong(ValueError):
    def __init__(self, name: str, length: int, max_len: int):
        super().__init__(f"field {name!r} is {length} characters; the limit is {max_len}")
        self.name = name
        self.length = length
        self.max_len = max_len


def _field(form, name: str, max_len: int) -> str:
    """Extract a form field.

    SW-060: oversized values are REJECTED (FieldTooLong), never silently
    truncated. Preserve submitted decoded values, including whitespace.
    """
    value = form.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        return ""
    if len(value) > max_len:
        raise FieldTooLong(name, len(value), max_len)
    return value


@router.get("/lab/counter-result")
async def counter_result(request: Request, receipt: int | None = None):
    import json
    s = _state(request)
    row = s.db.query_one("SELECT detail FROM lab_evidence WHERE id=? AND kind='lab.counter'", (receipt,))
    if row is None:
        return error_response(request, s.templates, s.db, s.settings, status_code=404,
                              title="No counter receipt", message="No stored counter event matches this receipt.")
    detail = json.loads(row["detail"])
    return page_response(request, s.templates, s.db, s.settings, "counter_result.html",
                         previous=detail["previous"], current=detail["current"])


@router.get("/lab")
async def lab_page(request: Request):
    s = _state(request)
    db = s.db
    counters = {"lab": 0}
    row = db.query_one("SELECT value FROM counters WHERE name = 'lab'")
    if row:
        counters["lab"] = int(row["value"])
    messages = db.query_all("SELECT * FROM messages ORDER BY id DESC LIMIT 10")
    evidence = db.query_all("SELECT * FROM lab_evidence ORDER BY id DESC LIMIT 8")
    task_specs = [{"kind": spec.kind, "title": spec.title,
                   "requires_approval": spec.requires_approval,
                   "available": spec.is_enabled()}
                  for spec in s.registry.list()]
    return page_response(
        request, s.templates, db, s.settings, "lab.html",
        counter_value=counters["lab"],
        messages=[dict(m) for m in messages],
        evidence_preview=[dict(e) for e in evidence],
        messages_total=db.table_count("messages"),
        evidence_total=db.table_count("lab_evidence"),
        challenges_total=db.table_count("challenges"),
        task_specs=task_specs,
    )


# 8. Durable async task submission (HTML form variant) ------------------------

@router.post("/lab/tasks/create")
async def lab_task_create(request: Request):
    s = _state(request)
    db, settings, engine = s.db, s.settings, s.engine
    session = await require_csrf(request, db, settings)
    form = await request.form()
    kind = _field(form, "kind", 100)
    payload_raw = form.get("payload")
    idempotency_key = _field(form, "idempotency_key", 128) or None
    if not kind:
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Missing kind", message="A task kind must be selected.",
                              back_href="/lab")
    try:
        payload = (parse_json_body(payload_raw.encode("utf-8"), max_bytes=settings.max_body_bytes)
                   if isinstance(payload_raw, str) and payload_raw.strip() else {})
    except ValueError as exc:
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Invalid payload",
                              message=f"The payload is not valid JSON: {exc}. Example: "
                                      '{"message": "hello"}', back_href="/lab")
    from samwise_companion.jobs.engine import (
        AdapterDisabledError, IdempotencyConflict, PayloadError, UnknownJobKind,
    )
    try:
        row, created = engine.submit(kind, payload, idempotency_key=idempotency_key,
                                     source="html-form", session_id=session.id[:16])
    except UnknownJobKind as exc:
        allowed = ", ".join(sp.kind for sp in engine.registry.list() if sp.is_enabled())
        return error_response(request, s.templates, db, settings, status_code=400,
                              title="Unknown task kind",
                              message=f"{exc.kind!r} is not allowlisted. Allowed: {allowed or '(none)'}.",
                              back_href="/lab")
    except PayloadError as exc:
        return error_response(request, s.templates, db, settings, status_code=400,
                              title="Invalid payload", message=str(exc), back_href="/lab")
    except AdapterDisabledError as exc:
        return error_response(request, s.templates, db, settings, status_code=403,
                              title="Operation disabled", message=str(exc), back_href="/lab")
    except IdempotencyConflict as exc:
        # SW-053: the HTML path must answer conflicts with 409, not a 500.
        record_evidence(request, db, settings, kind="lab.task_create", status=409,
                        detail={"conflict": "idempotency_key", "original_job": exc.job_id},
                        session=session)
        return error_response(request, s.templates, db, settings, status_code=409,
                              title="Idempotency conflict",
                              message=f"{exc} Submit the identical request to retrieve "
                                      f"the original job, or use a fresh key.",
                              back_href="/lab")
    record_evidence(request, db, settings, kind="lab.task_create", status=303,
                    detail={"job_id": row["id"], "kind": kind, "created": created},
                    session=session)
    return RedirectResponse(f"/tasks/{row['id']}", status_code=303)


# 3. Standard HTML POST form -------------------------------------------------

@router.post("/lab/form-post")
async def form_post(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    form = await request.form()
    try:
        name = _field(form, "name", 100)
        message = _field(form, "message", 2000)
    except FieldTooLong as exc:
        record_evidence(request, db, settings, kind="lab.form_post", status=422,
                        detail={"error": str(exc)}, session=session)
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Message too long",
                              message=f"{exc} Nothing was stored; submit 1..2000 "
                                      f"characters (or split the text).",
                              back_href="/lab")
    if not message.strip():
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Missing message",
                              message="The 'message' field is required (1..2000 characters).",
                              back_href="/lab")
    cur = db.execute(
        "INSERT INTO messages(channel, content, source, session_id, created_at) VALUES(?,?,?,?,?)",
        ("lab-form", message, "html-form", session.id[:16], utcnow_iso()),
    )
    message_id = int(cur.lastrowid or 0)
    record_evidence(request, db, settings, kind="lab.form_post", status=303,
                    detail={"message_id": message_id, "name": name or None,
                            "chars": len(message), "utf8_bytes": len(message.encode("utf-8")),
                            "encoding": request.headers.get("content-type", "").split(";")[0]}, session=session)
    return RedirectResponse(f"/lab/posted/{message_id}", status_code=303)


@router.get("/lab/posted/{message_id}")
async def posted_page(request: Request, message_id: int):
    s = _state(request)
    row = s.db.query_one("SELECT * FROM messages WHERE id = ?", (message_id,))
    if row is None:
        return error_response(request, s.templates, s.db, s.settings, status_code=404,
                              title="Not found", message=f"No stored message #{message_id}.",
                              back_href="/lab")
    return page_response(request, s.templates, s.db, s.settings, "form_posted.html",
                         message=dict(row))


# 4. JavaScript JSON POST experiment -----------------------------------------

@router.post("/lab/json-post")
async def json_post(request: Request):
    """JSON POST experiment. Accepts JSON with X-CSRF-Token header.

    Note: unlike /api/messages this endpoint deliberately echoes what it
    received, so the client can verify the round trip byte-for-byte.
    """
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    try:
        body = parse_json_body(await request.body(), max_bytes=settings.max_body_bytes)
    except ValueError as exc:
        record_evidence(request, db, settings, kind="lab.json_post", status=400,
                        detail={"error": str(exc)}, session=session)
        return JSONResponse({"ok": False, "error": "invalid_json", "detail": str(exc)},
                            status_code=400)
    message = body.get("message")
    # SW-059: exact fidelity — stored and echoed exactly as submitted.
    if not isinstance(message, str) or not message.strip() or len(message) > 2000:
        record_evidence(request, db, settings, kind="lab.json_post", status=422,
                        detail={"error": "message must be a string of 1..2000 chars"},
                        session=session)
        return JSONResponse({"ok": False, "error": "invalid_message",
                             "detail": "message must be a string of 1..2000 characters"},
                            status_code=422)
    stored_at = utcnow_iso()
    cur = db.execute(
        "INSERT INTO messages(channel, content, source, session_id, created_at) VALUES(?,?,?,?,?)",
        ("lab-json", message, "json-post", session.id[:16], stored_at),
    )
    message_id = int(cur.lastrowid or 0)
    # SW-061: characters and UTF-8 bytes are both reported, correctly labeled.
    record_evidence(request, db, settings, kind="lab.json_post", status=200,
                    detail={"message_id": message_id, "chars": len(message),
                            "utf8_bytes": len(message.encode("utf-8"))},
                    session=session)
    return JSONResponse({
        "ok": True,
        "received": {"message": message,
                     "chars": len(message),
                     "utf8_bytes": len(message.encode("utf-8"))},
        "stored_message_id": message_id,
        "stored_at": stored_at,
    })


# 5+6. Persistent messages + counter -----------------------------------------

@router.post("/lab/messages")
async def lab_message_post(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    form = await request.form()
    try:
        content = _field(form, "content", 4000)
    except FieldTooLong as exc:
        record_evidence(request, db, settings, kind="lab.messages", status=422,
                        detail={"error": str(exc)}, session=session)
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Content too long",
                              message=f"{exc} Nothing was stored; submit 1..4000 characters.",
                              back_href="/lab")
    if not content.strip():
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Missing content",
                              message="The 'content' field is required (1..4000 characters).",
                              back_href="/lab")
    cur = db.execute(
        "INSERT INTO messages(channel, content, source, session_id, created_at) VALUES(?,?,?,?,?)",
        ("general", content, "html-form", session.id[:16], utcnow_iso()),
    )
    message_id = int(cur.lastrowid or 0)
    record_evidence(request, db, settings, kind="lab.messages", status=303,
                    detail={"message_id": message_id, "chars": len(content),
                            "utf8_bytes": len(content.encode("utf-8"))}, session=session)
    return RedirectResponse(f"/lab/posted/{message_id}", status_code=303)


@router.post("/lab/counter")
async def lab_counter_post(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    with db.transaction():
        db.execute(
            "INSERT INTO counters(name, value, updated_at) VALUES('lab', 1, ?) "
            "ON CONFLICT(name) DO UPDATE SET value = value + 1, updated_at = excluded.updated_at",
            (utcnow_iso(),),
        )
        current = int(db.scalar("SELECT value FROM counters WHERE name = 'lab'"))
        receipt = record_evidence(request, db, settings, kind="lab.counter", status=303,
                                  detail={"previous": current - 1, "current": current}, session=session)
    if receipt is None:
        return error_response(request, s.templates, db, settings, status_code=200,
                              title="Increment committed; receipt unavailable",
                              message="The counter increased, but its evidence could not be recorded. Do not retry.")
    return RedirectResponse(f"/lab/counter-result?receipt={receipt}", status_code=303)


# 7. Challenge-response -------------------------------------------------------

@router.post("/lab/challenge/issue")
async def challenge_issue(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    challenge = new_challenge(db)
    record_evidence(request, db, settings, kind="lab.challenge.issue", status=303,
                    detail={"challenge_id": challenge["challenge_id"]}, session=session)
    return RedirectResponse(f"/lab/challenge/{challenge['challenge_id']}", status_code=303)


@router.get("/lab/challenge/{challenge_id}")
async def challenge_page(request: Request, challenge_id: str):
    s = _state(request)
    row = s.db.query_one("SELECT * FROM challenges WHERE id = ?", (challenge_id,))
    if row is None:
        return error_response(request, s.templates, s.db, s.settings, status_code=404,
                              title="Unknown challenge",
                              message=f"No challenge with id {challenge_id}.", back_href="/lab")
    return page_response(request, s.templates, s.db, s.settings, "challenge.html",
                         challenge=dict(row))


@router.post("/lab/challenge/solve")
async def challenge_solve_form(request: Request):
    s = _state(request)
    db, settings = s.db, s.settings
    session = await require_csrf(request, db, settings)
    form = await request.form()
    challenge_id = _field(form, "challenge_id", 64)
    nonce = _field(form, "nonce", 256)
    if not challenge_id or not nonce:
        return error_response(request, s.templates, db, settings, status_code=422,
                              title="Missing fields",
                              message="Both challenge_id and nonce are required.",
                              back_href="/lab")
    ok, payload = _solve_challenge(db, challenge_id, nonce)
    record_evidence(request, db, settings, kind="lab.challenge.solve",
                    status=303 if ok else 403,
                    detail={"challenge_id": challenge_id, "solved": ok,
                            "replay": bool(payload.get("replay")),
                            "invalid_replay": bool(payload.get("invalid_replay"))},
                    session=session)
    if ok:
        return RedirectResponse(f"/lab/challenge/{challenge_id}", status_code=303)
    return error_response(request, s.templates, db, settings, status_code=403,
                          title="Challenge mismatch",
                          message=payload.get("detail", "The submitted nonce did not match."),
                          back_href=f"/lab/challenge/{challenge_id}")


# 10. Browser session persistence ----------------------------------------------

@router.get("/lab/session")
async def session_page(request: Request):
    s = _state(request)
    from samwise_companion.security import (
        bump_visits,
        get_session,
        new_session,
        set_session_cookie,
    )

    db, settings = s.db, s.settings
    session = get_session(db, settings, request.cookies.get(settings.session_cookie))
    created = False
    if session is None:
        session = new_session(db, settings)
        created = True
    visits = bump_visits(db, session.id)  # persist the increment, then report it
    record_evidence(request, db, settings, kind="lab.session", status=200,
                    detail={"created": created, "visits": visits}, session=session)
    response = page_response(
        request, templates=s.templates, db=db, settings=settings,
        template_name="session.html",
        session=session, count_visit=False,
        sess=session, created=created, visits=visits,
    )
    if created:
        set_session_cookie(response, session.id, settings)
    return response


# 11. Audio playback experiment -------------------------------------------------

@router.get("/lab/audio/test-tone.wav")
async def test_tone(request: Request):
    from samwise_companion.web.deps import STATIC_DIR

    path = STATIC_DIR / "audio" / "test-tone.wav"
    if not path.is_file():
        return error_response(request, _state(request).templates, _state(request).db,
                              _state(request).settings, status_code=404,
                              title="Audio unavailable",
                              message="The bundled test tone is missing from this install.",
                              back_href="/lab")
    record_evidence(request, _state(request).db, _state(request).settings,
                    kind="lab.audio", status=200,
                    detail={"file": "test-tone.wav", "bytes": path.stat().st_size})
    return FileResponse(path, media_type="audio/wav", filename="test-tone.wav")


# 12. Evidence viewer ------------------------------------------------------------

@router.get("/lab/evidence")
async def evidence_page(request: Request, kind: str | None = None):
    s = _state(request)
    limit = 200
    sql = "SELECT * FROM lab_evidence"
    params: list = []
    if kind:
        sql += " WHERE kind = ?"
        params.append(kind)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = s.db.query_all(sql, tuple(params))
    kinds = [r["kind"] for r in s.db.query_all("SELECT DISTINCT kind FROM lab_evidence ORDER BY kind")]
    return page_response(request, s.templates, s.db, s.settings, "evidence.html",
                         evidence=[dict(r) for r in rows], kinds=kinds,
                         filter_kind=kind or "", evidence_total=s.db.table_count("lab_evidence"))
