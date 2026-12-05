"""FastAPI application assembly: middleware, lifespan, exception handlers.

Security posture (enforced here and in deps/lab/api modules):

* binding is loopback-only (enforced in config, re-asserted in the banner);
* strict Host validation on every request;
* Origin / Sec-Fetch-Site validation on every unsafe method;
* request-body size limit;
* CSRF token bound to a server-side session for every unsafe request;
* durable audit records for every mutating request (accepted or rejected);
* OpenAPI/Swagger UI disabled (the shipped /api/capabilities directory plus
  docs/API.md are the contract, and no third-party CDN assets are loaded).
"""

from __future__ import annotations

import logging
import ipaddress
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware

from samwise_companion.adapters.base import AdapterError, AdapterRegistry
from samwise_companion.adapters.ollama import OllamaAdapter
from samwise_companion.config import Settings, ensure_data_dir, load_settings, validate_settings
from samwise_companion.db import Database
from samwise_companion.jobs.engine import (
    AdapterDisabledError,
    ApprovalError,
    JobEngine,
    PayloadError,
    UnknownJobKind,
)
from samwise_companion.jobs.tasks import build_default_registry
from samwise_companion.security import audit, ensure_setup_token
from samwise_companion.version import APP_NAME, APP_VENDOR, __version__
from samwise_companion.voice import VoiceService
from samwise_companion.web.deps import (
    STATIC_DIR,
    TEMPLATES_DIR,
    CsrfFailure,
    error_response,
)

log = logging.getLogger("samwise_companion")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class AppState:
    """Typed access to application wiring stored on ``app.state``."""

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


def get_state(request: Request) -> AppState:
    return request.app.state.companion


class LocalSecurityMiddleware(BaseHTTPMiddleware):
    """Host/Origin/size gate + durable audit of mutating requests."""

    def __init__(self, app, *, settings: Settings, db: Database, templates: Jinja2Templates):
        super().__init__(app)
        self.settings = settings
        self.db = db
        self.templates = templates

    async def dispatch(self, request: Request, call_next):
        from samwise_companion.security import host_is_trusted, origin_is_trusted

        try:
            local = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if not local:
            return self._deny(request, 403, "Non-local peer", "Only loopback peers are accepted.")
        # 1. Strict Host validation (protects against DNS-rebinding and
        #    remote browsers that resolve a name to loopback).
        if len(request.headers.getlist("host")) != 1 or not host_is_trusted(request.headers.get("host"), self.settings):
            return self._deny(request, 403, "Untrusted Host",
                              "This application answers only to 127.0.0.1/localhost.")

        # 2. Bounded request size.
        raw_len = request.headers.get("content-length")
        if raw_len is not None and (len(request.headers.getlist("content-length")) != 1 or
                not raw_len.isascii() or not raw_len.isdigit() or len(raw_len) > 16):
            return self._deny(request, 400, "Invalid Content-Length", "Expected one byte count.")
        if raw_len and int(raw_len) > self.settings.max_body_bytes:
            return self._deny(request, 413, "Request too large",
                              f"Bodies are limited to {self.settings.max_body_bytes} bytes.")

        # 3. Cross-site request defenses (Origin + Sec-Fetch-Site).
        if request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and (len(request.headers.getlist("origin")) != 1 or
                                       not origin_is_trusted(origin, self.settings)):
                return self._deny(request, 403, "Untrusted Origin",
                                  "Cross-site POSTs are not accepted.")
            if request.headers.get("sec-fetch-site") == "cross-site":
                return self._deny(request, 403, "Cross-site request rejected",
                                  "This endpoint only accepts same-site requests.")

        # Bound actual bytes, including chunked requests, before the framework's
        # form/JSON parser can buffer them. Starlette's cached request replays
        # the accepted body to call_next. No temporary upload files are needed.
        if request.method not in SAFE_METHODS or raw_len or "transfer-encoding" in request.headers:
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > self.settings.max_body_bytes:
                    return self._deny(request, 413, "Request too large", "Body exceeds the configured limit.")
                body.extend(chunk)
            request._body = bytes(body)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Chromium may serialize a same-origin HTML form POST's Origin as
        # "null" under no-referrer. Retain origin for our own pages only;
        # keep the strict Origin gate (including refusal of "null").
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"

        # 4. Durable audit of every mutating request, accepted or not.
        if request.method not in SAFE_METHODS:
            verified = getattr(request.state, "verified_session_ref", None)
            actor = "session:" + verified if verified else "request (unverified)"
            audit(self.db, actor=actor, action="http.post", path=request.url.path,
                  status=response.status_code,
                  detail={"user_agent": request.headers.get("user-agent"),
                          "origin": request.headers.get("origin")})
        return response

    def _deny(self, request: Request, status_code: int, title: str, message: str):
        audit(self.db, actor="reject", action="http.rejected", path=request.url.path,
              status=status_code, detail={"reason": title})
        # No session creation, cookie or CSRF material before the trust gate.
        from fastapi.responses import JSONResponse, PlainTextResponse
        if request.url.path.startswith("/api/"):
            return JSONResponse({"ok": False, "error": title, "detail": message}, status_code=status_code)
        return PlainTextResponse(f"{title}: {message}", status_code=status_code)


def create_app(settings: Settings | None = None, *, http_client=None) -> FastAPI:
    """Build the fully wired application.

    ``http_client`` allows tests to inject an ``httpx.AsyncClient`` backed by
    ``MockTransport``; production builds create a real loopback client.
    """
    settings = settings or load_settings()
    validate_settings(settings)
    ensure_data_dir(settings)
    db = Database(settings.db_path)

    # --- adapters + task allowlist -------------------------------------
    def ollama_enabled() -> bool:
        flag = db.get_meta("adapters.ollama.enabled")
        if flag is None:
            return bool(settings.ollama_enabled)
        return flag.strip().lower() in {"1", "true", "yes", "on"}

    registry = build_default_registry()
    voice = VoiceService(settings, db)
    registry.register(voice.speech_spec())
    registry.register(voice.stop_spec())
    adapters = AdapterRegistry()
    ollama = OllamaAdapter(settings, http=http_client, enabled_fn=ollama_enabled)
    ollama.attach_db(db)
    adapters.register(ollama)
    registry.register(ollama.job_spec())

    engine = JobEngine(
        db, settings, registry,
        default_max_attempts=settings.job_max_attempts,
        poll_seconds=settings.job_poll_seconds,
        backoff_base_seconds=settings.job_backoff_base_seconds,
        backoff_max_seconds=settings.job_backoff_max_seconds,
        timeout_min_seconds=settings.job_timeout_min_seconds,
        timeout_max_seconds=settings.job_timeout_max_seconds,
        lease_seconds=settings.job_lease_seconds,
        max_concurrent_jobs=settings.max_concurrent_jobs,
        approval_ttl_seconds=settings.approval_ttl_seconds,
    )

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.companion.started_at = datetime.now(timezone.utc)
        try:
            if ensure_setup_token(db, settings):
                log.info("Human setup credential is in the private data directory (setup-token.txt).")
            summary = engine.recover()
            log.info("restart recovery: %s", summary)
            await engine.start()
            log.info("Samwise Companion ready on http://%s:%s (localhost only)", settings.host, settings.port)
            yield
        finally:
            await engine.stop()  # releases owned leases gracefully (SW-003)
            await ollama.shutdown()
            await voice.close()
            db.close()

    app = FastAPI(
        title=APP_NAME,
        description=f"{APP_VENDOR} — local capability companion for the Samwise Dot.",
        version=__version__,
        lifespan=lifespan,
        # Machine-readable contract lives at /api/capabilities + docs/API.md.
        # Swagger UI would pull CDN assets, which this release forbids.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.companion = AppState(
        db=db,
        settings=settings,
        engine=engine,
        registry=registry,
        adapters=adapters,
        ollama=ollama,
        voice=voice,
        templates=templates,
        started_at=datetime.now(timezone.utc),
        ollama_enabled_fn=ollama_enabled,
    )

    app.add_middleware(LocalSecurityMiddleware, settings=settings, db=db, templates=templates)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # --- routers ---------------------------------------------------------
    from samwise_companion.web import api, lab, pages

    app.include_router(api.router)
    app.include_router(pages.router)
    app.include_router(lab.router)

    # --- exception handlers ------------------------------------------------
    @app.exception_handler(lab.FieldTooLong)
    async def _long_field(request: Request, exc: lab.FieldTooLong):
        return error_response(request, templates, db, settings, status_code=422,
                              title="Form field too long", message=str(exc), back_href="/lab")

    @app.exception_handler(CsrfFailure)
    async def _csrf_handler(request: Request, exc: CsrfFailure):
        audit(db, actor="reject", action="csrf.rejected", path=request.url.path, status=403,
              detail=exc.message)
        return error_response(request, templates, db, settings, status_code=403,
                              title="CSRF validation failed", message=exc.message,
                              back_href=request.url.path)

    @app.exception_handler(UnknownJobKind)
    async def _unknown_kind(request: Request, exc: UnknownJobKind):
        allowed = ", ".join(s.kind for s in registry.list() if s.is_enabled())
        return error_response(request, templates, db, settings, status_code=400,
                              title="Unknown job kind",
                              message=f"{exc.kind!r} is not an allowlisted task kind. "
                                      f"Allowed: {allowed or '(none)'}.")

    @app.exception_handler(PayloadError)
    async def _payload_error(request: Request, exc: PayloadError):
        return error_response(request, templates, db, settings, status_code=400,
                              title="Invalid payload", message=str(exc))

    @app.exception_handler(AdapterDisabledError)
    async def _adapter_disabled(request: Request, exc: AdapterDisabledError):
        return error_response(request, templates, db, settings, status_code=403,
                              title="Operation disabled", message=str(exc))

    @app.exception_handler(AdapterError)
    async def _adapter_error(request: Request, exc: AdapterError):
        return error_response(request, templates, db, settings, status_code=502,
                              title="Adapter failure", message=str(exc))

    @app.exception_handler(ApprovalError)
    async def _approval_error(request: Request, exc: ApprovalError):
        return error_response(request, templates, db, settings, status_code=403,
                              title="Approval refused", message=exc.reason,
                              back_href="/permissions")

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        summary = "; ".join(
            f"{'.'.join(str(loc) for loc in err.get('loc', []))}: {err.get('msg', 'invalid')}"
            for err in exc.errors()[:5]
        )
        return error_response(request, templates, db, settings, status_code=422,
                              title="Invalid request", message=summary or "validation failed")

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        audit(db, actor="system", action="http.error", path=request.url.path, status=500,
              detail=f"{type(exc).__name__}: {exc}")
        return error_response(request, templates, db, settings, status_code=500,
                              title="Internal error",
                              message="An unexpected error occurred; it has been recorded "
                                      "in the audit log.")

    return app
