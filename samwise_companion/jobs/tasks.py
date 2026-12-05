"""Built-in deterministic task types.

These tasks are deliberately harmless and AI-free: they exist to prove the
communication pipeline (submit → persist → execute → retrieve) independently
of any local model. Validation is strict — unknown/invalid payloads fail at
submission time with a clear message, never inside the executor.
"""

from __future__ import annotations

import asyncio
import string
from typing import Any

from samwise_companion.jobs.engine import JobContext, PayloadError, TaskRegistry, TaskSpec

MAX_TEXT_CHARS = 20_000

TRANSFORM_OPERATIONS = {
    "reverse", "upper", "lower", "title", "word_count", "char_count", "sort_lines", "rot13",
}


def _require_str(payload: dict[str, Any], key: str, *, max_chars: int = MAX_TEXT_CHARS,
                 allow_empty: bool = False) -> str:
    """Exact-fidelity string extraction (SW-056): whitespace is NEVER stripped —
    the executor must see and return precisely what was submitted."""
    value = payload.get(key)
    if not isinstance(value, str):
        raise PayloadError(f"payload.{key} must be a string")
    if not value.strip() and not allow_empty:
        raise PayloadError(f"payload.{key} must not be empty or whitespace-only")
    if len(value) > max_chars:
        raise PayloadError(f"payload.{key} exceeds {max_chars} characters")
    return value


def _reject_unknown_fields(payload: dict[str, Any], allowed: set[str], kind: str) -> None:
    """SW-057: unknown payload fields are explicit errors, never silently dropped."""
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PayloadError(
            f"payload for {kind} has unknown fields: {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(allowed))} "
            f"(silently discarding them could hide a mistake on the caller's side)"
        )


def _optional_int(payload: dict[str, Any], key: str, *, lo: int, hi: int, default: int) -> int:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise PayloadError(f"payload.{key} must be an integer")
    if not lo <= value <= hi:
        raise PayloadError(f"payload.{key} must be between {lo} and {hi}")
    return value


# ---------------------------------------------------------------------------
# echo
# ---------------------------------------------------------------------------

def _echo_validate(payload: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_fields(payload, {"message", "repeat"}, "echo")
    message = _require_str(payload, "message", max_chars=10_000)
    repeat = _optional_int(payload, "repeat", lo=1, hi=100, default=1)
    return {"message": message, "repeat": repeat}


async def _echo_run(ctx: JobContext) -> dict[str, Any]:
    await ctx.checkpoint()
    message: str = ctx.payload["message"]
    # `repeat` is normalized at submission; tolerate rows created before
    # normalization existed (restart-recovery of legacy rows).
    repeat = int(ctx.payload.get("repeat", 1) or 1)
    await ctx.checkpoint()
    output = "\n".join([message] * repeat)
    return {
        "echo": message,
        "repeat": repeat,
        "output": output,
        "chars": len(output),
    }


ECHO_TASK = TaskSpec(
    kind="echo",
    title="Echo",
    description="Returns the submitted message verbatim (optionally repeated). "
                "Harmless proof that a job can be created, executed and retrieved.",
    default_timeout_seconds=15.0,
    validate_fn=_echo_validate,
    run_fn=_echo_run,
)


# ---------------------------------------------------------------------------
# transform
# ---------------------------------------------------------------------------

def _transform_validate(payload: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_fields(payload, {"text", "operation"}, "transform")
    text = _require_str(payload, "text")
    operation = payload.get("operation")
    if not isinstance(operation, str) or operation not in TRANSFORM_OPERATIONS:
        allowed = ", ".join(sorted(TRANSFORM_OPERATIONS))
        raise PayloadError(f"payload.operation must be one of: {allowed}")
    return {"text": text, "operation": operation}


async def _transform_run(ctx: JobContext) -> dict[str, Any]:
    await ctx.checkpoint()
    text: str = ctx.payload["text"]
    op: str = ctx.payload["operation"]
    if op == "reverse":
        output = text[::-1]
    elif op == "upper":
        output = text.upper()
    elif op == "lower":
        output = text.lower()
    elif op == "title":
        output = string.capwords(text)
    elif op == "word_count":
        output = str(len(text.split()))
    elif op == "char_count":
        output = str(len(text))
    elif op == "sort_lines":
        output = "\n".join(sorted(text.splitlines()))
    elif op == "rot13":
        # codecs.str codec via translate table; deterministic and dependency-free
        table = str.maketrans(
            string.ascii_lowercase + string.ascii_uppercase,
            string.ascii_lowercase[13:] + string.ascii_lowercase[:13]
            + string.ascii_uppercase[13:] + string.ascii_uppercase[:13],
        )
        output = text.translate(table)
    else:  # pragma: no cover - validation prevents this
        raise PayloadError(f"unsupported operation {op!r}")
    await ctx.checkpoint()
    return {"operation": op, "input_chars": len(text), "output": output}


TRANSFORM_TASK = TaskSpec(
    kind="transform",
    title="Text transformation",
    description="Deterministic text transforms: reverse, upper, lower, title, "
                "word_count, char_count, sort_lines, rot13.",
    default_timeout_seconds=15.0,
    validate_fn=_transform_validate,
    run_fn=_transform_run,
)


# ---------------------------------------------------------------------------
# delay
# ---------------------------------------------------------------------------

def _delay_validate(payload: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_fields(payload, {"seconds", "label"}, "delay")
    seconds = payload.get("seconds", 2)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise PayloadError("payload.seconds must be a number")
    import math as _math

    if not _math.isfinite(seconds) or not 0 <= seconds <= 120:
        raise PayloadError("payload.seconds must be a finite number between 0 and 120")
    label = payload.get("label", "")
    if not isinstance(label, str):
        raise PayloadError("payload.label must be a string")
    if len(label) > 120:
        raise PayloadError("payload.label exceeds 120 characters")
    return {"seconds": float(seconds), "label": label}


async def _delay_run(ctx: JobContext) -> dict[str, Any]:
    seconds: float = float(ctx.payload["seconds"])
    slept = 0.0
    # Sleep in small slices so cancellation and deadlines are honored.
    while slept < seconds:
        await ctx.checkpoint()
        step = min(0.2, seconds - slept)
        await asyncio.sleep(step)
        slept += step
    await ctx.checkpoint()
    return {"slept_seconds": round(slept, 3), "label": ctx.payload.get("label", "")}


DELAY_TASK = TaskSpec(
    kind="delay",
    title="Delayed completion",
    description="Sleeps for N seconds (0-120) then reports completion. Proves "
                "asynchronous execution, status polling, cancellation and timeouts.",
    default_timeout_seconds=130.0,
    validate_fn=_delay_validate,
    run_fn=_delay_run,
)


# ---------------------------------------------------------------------------
# diagnostic_fail
# ---------------------------------------------------------------------------

def _diag_validate(payload: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown_fields(payload, {"message"}, "diagnostic_fail")
    message = payload.get("message", "diagnostic failure requested by caller")
    if not isinstance(message, str):
        raise PayloadError("payload.message must be a string")
    if len(message) > 200:
        raise PayloadError("payload.message exceeds 200 characters")
    return {"message": message}


async def _diag_run(ctx: JobContext) -> dict[str, Any]:
    await ctx.checkpoint()
    raise RuntimeError(f"diagnostic failure: {ctx.payload.get('message', '')}")


DIAGNOSTIC_FAIL_TASK = TaskSpec(
    kind="diagnostic_fail",
    title="Diagnostic failure (test)",
    description="Always fails deterministically. Used to verify bounded retries, "
                "error reporting and terminal failure states.",
    default_timeout_seconds=15.0,
    validate_fn=_diag_validate,
    run_fn=_diag_run,
)


def build_default_registry() -> TaskRegistry:
    registry = TaskRegistry()
    for spec in (ECHO_TASK, TRANSFORM_TASK, DELAY_TASK, DIAGNOSTIC_FAIL_TASK):
        registry.register(spec)
    return registry
