"""Visible diagnostic degradation (SW-024/026/044).

Evidence, job-event and audit writes are non-blocking by design (a broken
diagnostics sink must never take the application down), but their failures can
no longer disappear silently: every failure increments a process-local,
health-visible counter and is logged. Counts reset at restart; they are not
a persisted or cross-worker total. ``/api/health`` exposes the snapshot so
an operator (or reviewer) can see degradation immediately.
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger("samwise.diagnostics")

_LOCK = threading.Lock()
_counters: dict[str, int] = {}
_KINDS = ("evidence_write_failures", "job_event_write_failures", "audit_write_failures")


def record_failure(kind: str, exc: BaseException | None = None) -> int:
    """Increment a named failure counter and log the event (visible degradation)."""
    if kind not in _KINDS:
        raise ValueError(f"unknown diagnostic kind {kind!r}")
    with _LOCK:
        _counters[kind] = _counters.get(kind, 0) + 1
        current = _counters[kind]
    detail = f": {type(exc).__name__}" if exc is not None else ""
    log.warning("diagnostic write failure #%d (%s%s)", current, kind, detail)
    return current


def snapshot() -> dict[str, int]:
    """Health-visible snapshot of all diagnostic failure counters."""
    with _LOCK:
        return {kind: int(_counters.get(kind, 0)) for kind in _KINDS}


def reset() -> None:
    """Test hook: zero the counters."""
    with _LOCK:
        _counters.clear()
