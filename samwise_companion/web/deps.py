"""Web request helpers: sessions, CSRF enforcement, rendering, evidence."""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pathlib import Path

from samwise_companion.security import (
    SessionRecord,
    add_evidence,
    bump_visits,
    get_session,
    new_session,
    set_session_cookie,
)
from samwise_companion.version import APP_NAME, __version__

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

CSRF_FAILURE = "CsrfFailure"


class CsrfFailure(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def get_or_create_session(request: Request, db, settings) -> tuple[SessionRecord, bool]:
    """Fetch the caller's session, creating one (and its cookie) if needed."""
    session = get_session(db, settings, request.cookies.get(settings.session_cookie))
    if session is None:
        session = new_session(db, settings)
        return session, True
    return session, False


def current_session(request: Request, db, settings) -> SessionRecord | None:
    return get_session(db, settings, request.cookies.get(settings.session_cookie))


async def require_csrf(request: Request, db, settings) -> SessionRecord:
    """Validate the CSRF token for an unsafe request.

    JSON clients send ``X-CSRF-Token``; HTML forms send the ``csrf_token``
    field. The token must match the caller's session. Raises :class:`CsrfFailure`.
    """
    session = current_session(request, db, settings)
    if session is None:
        raise CsrfFailure("no active session: GET a page first to establish one")
    header_token = request.headers.get("x-csrf-token")
    if header_token:
        presented = header_token.strip()
    else:
        content_type = request.headers.get("content-type", "")
        if "json" in content_type:
            raise CsrfFailure("missing X-CSRF-Token header for JSON request")
        form = await request.form()
        presented = form.get("csrf_token")
        if isinstance(presented, str):
            presented = presented.strip()
    from samwise_companion.security import csrf_matches, session_reference

    if not csrf_matches(session, presented):
        raise CsrfFailure("invalid or missing CSRF token")
    request.state.verified_session_ref = session_reference(session.id)[:16]
    return session


def page_response(
    request: Request,
    templates: Jinja2Templates,
    db,
    settings,
    template_name: str,
    status_code: int = 200,
    *,
    session: SessionRecord | None = None,
    count_visit: bool = True,
    **context: Any,
) -> HTMLResponse:
    """Render a server-side page, managing the session and shared context."""
    created = False
    if session is None:
        session, created = get_or_create_session(request, db, settings)
    if count_visit:
        bump_visits(db, session.id)
    context.setdefault("request", request)
    context.setdefault("app_version", __version__)
    context.setdefault("app_name", APP_NAME)
    context.setdefault("csrf_token", session.csrf_token)
    context.setdefault("path", request.url.path)
    response = templates.TemplateResponse(
        request, template_name, context, status_code=status_code
    )
    if created:
        set_session_cookie(response, session.id, settings)
    return response


def error_response(
    request: Request,
    templates: Jinja2Templates,
    db,
    settings,
    *,
    status_code: int,
    title: str,
    message: str,
    back_href: str = "/",
) -> HTMLResponse | JSONResponse:
    """HTML error page for humans, JSON for API clients."""
    if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": False, "error": title, "detail": message},
                            status_code=status_code)
    return page_response(
        request, templates, db, settings, "error.html", status_code=status_code,
        count_visit=False, error_title=title, error_message=message, back_href=back_href,
    )


def record_evidence(
    request: Request,
    db,
    settings,
    *,
    kind: str,
    status: int | None = None,
    detail: dict[str, Any] | None = None,
    session: SessionRecord | None = None,
) -> int | None:
    """Persist a timestamped communication-evidence record for the lab.

    The lookup is READ-ONLY (SW-025): logging on a GET must not slide the
    session's expiry window or otherwise mutate the session row. Failures are
    visible (SW-024): add_evidence records them on the /api/health diagnostics
    counters — they never disappear silently.
    """
    try:
        if session is None:
            from samwise_companion.security import peek_session

            session = peek_session(db, settings, request.cookies.get(settings.session_cookie))
    except Exception as exc:
        from samwise_companion.diagnostics import record_failure
        record_failure("evidence_write_failures", exc)
        return None
    try:
        return add_evidence(
            db,
            kind=kind,
            method=request.method,
            path=request.url.path,
            origin=request.headers.get("origin"),
            user_agent=request.headers.get("user-agent"),
            session_id=(session.id[:16] if session else None),
            status=status,
            detail=detail,
        )
    except Exception:
        # add_evidence is the single accounting point for insert failures.
        return None


def _reject_non_finite(token: str):
    """SW-032: NaN/Infinity are not valid JSON values and are rejected here so
    they can never enter payloads, settings or stored documents."""
    raise ValueError(f"non-finite number {token} is not valid JSON for this application")


def parse_json_body(raw: bytes | None, *, max_bytes: int) -> dict[str, Any]:
    """Parse a JSON object body with a strict size limit and strict value set."""
    if raw is None or not raw:
        raise ValueError("empty JSON body")
    if len(raw) > max_bytes:
        raise ValueError(f"JSON body exceeds {max_bytes} bytes")
    try:
        def pairs(items):
            obj = {}
            for k, v in items:
                if k in obj:
                    raise ValueError("duplicate JSON object key")
                obj[k] = v
            return obj

        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_non_finite,
                          object_pairs_hook=pairs)
        # Reject unpaired surrogates and exponent overflow before SQLite or a
        # response encoder sees them. Never normalize valid Unicode text.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data
