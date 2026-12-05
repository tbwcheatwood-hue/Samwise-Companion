"""Optional Ollama adapter.

Verified evidence (from the real Samwise Dot, through its authorized Ubuntu
browser): ``GET http://127.0.0.1:11434/api/version`` returned
``{"version":"0.32.15"}``. Everything else (model listing, inference POST)
is implemented against Ollama's documented local API but remains UNVERIFIED
until the Dot exercises it.

Safety properties:
* read-only by default — health check and model discovery are GETs;
* inference is a job kind (``ollama.generate``) that requires human PIN
  approval for every execution, and the adapter must be explicitly enabled;
* the model name is validated against actual model discovery before running;
* no call ever downloads or mutates models (``/api/pull`` is never used);
* all requests carry bounded timeouts and land on a loopback base URL only.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from samwise_companion.adapters.base import AdapterError, AdapterHealth, AdapterStatus, ApplicationAdapter
from samwise_companion.config import validate_settings
from samwise_companion.jobs.engine import AdapterProtocolError
from samwise_companion.jobs.engine import JobContext, PayloadError, TaskSpec
from samwise_companion.security import audit

MODEL_NAME_RE = re.compile(r"^[\w][\w.:/+-]{0,120}$")

#: SW-023: allowlisted generation options with hard bounds.
OPTION_BOUNDS: dict[str, tuple[int, int]] = {
    "num_predict": (1, 32_768),
    "num_ctx": (128, 131_072),
    "num_batch": (1, 512),
    "num_keep": (0, 8_192),
    "top_k": (1, 100),
    "top_p": (0, 1),          # float 0..1
    "min_p": (0, 1),
    "temperature": (0, 2),
    "repeat_penalty": (0.5, 2.5),
    "presence_penalty": (-2.0, 2.0),
    "frequency_penalty": (-2.0, 2.0),
    "mirostat_tau": (0, 10),
    "mirostat_eta": (0, 1),
    "seed": (0, 2**63 - 1),
    "repeat_last_n": (0, 8_192),
}
ALLOWED_OPTION_KEYS = set(OPTION_BOUNDS) | {"stop", "mirostat"}
_FLOAT_OPTIONS = {"top_p", "min_p", "temperature", "repeat_penalty",
                  "presence_penalty", "frequency_penalty", "mirostat_eta",
                  "mirostat_tau"}


def validate_generation_options(options: dict[str, Any]) -> dict[str, Any]:
    """Validate/bound Ollama generation options (SW-023). Unknown keys and
    out-of-bounds or non-finite values are explicit rejections."""
    import math

    if not isinstance(options, dict):
        raise PayloadError("payload.options must be an object")
    unknown = sorted(set(options) - ALLOWED_OPTION_KEYS)
    if unknown:
        raise PayloadError(
            f"payload.options has unsupported keys: {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(ALLOWED_OPTION_KEYS))}")
    validated: dict[str, Any] = {}
    for key, value in options.items():
        if key == "stop":
            if (not isinstance(value, list) or not value
                    or len(value) > 16
                    or not all(isinstance(s, str) and len(s) <= 64 for s in value)):
                raise PayloadError("payload.options.stop must be a list of 1..16 strings of <=64 chars")
            validated[key] = value
            continue
        if key == "mirostat":
            if isinstance(value, bool) or not isinstance(value, int) or value not in (0, 1, 2):
                raise PayloadError("payload.options.mirostat must be 0, 1 or 2")
            validated[key] = value
            continue
        lo, hi = OPTION_BOUNDS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PayloadError(f"payload.options.{key} must be a number")
        if isinstance(value, float) and not math.isfinite(value):
            raise PayloadError(f"payload.options.{key} must be finite (got {value!r})")
        if not lo <= value <= hi:
            raise PayloadError(f"payload.options.{key} must be between {lo} and {hi}")
        if key not in _FLOAT_OPTIONS and not isinstance(value, int):
            raise PayloadError(f"payload.options.{key} must be an integer")
        validated[key] = float(value) if key in _FLOAT_OPTIONS else int(value)
    return validated


class OllamaAdapter(ApplicationAdapter):
    name = "ollama"
    title = "Ollama (local model runtime)"
    description = (
        "Read-only health checks and model discovery; explicitly approved "
        "inference jobs only. Never downloads models. Disabled until enabled "
        "in Settings."
    )

    def __init__(
        self,
        settings,
        *,
        http: httpx.AsyncClient | None = None,
        enabled_fn: Callable[[], bool] | None = None,
    ):
        super().__init__(settings)
        validate_settings(settings)
        origin = urlsplit(settings.ollama_base_url)
        # Use the numeric loopback address even for the friendly localhost alias.
        self._base_url = f"{origin.scheme}://127.0.0.1" + (f":{origin.port}" if origin.port else "")
        self._enabled_fn = enabled_fn or (lambda: settings.ollama_enabled)
        self._owns_client = http is None
        self._http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.ollama_health_timeout_seconds), trust_env=False,
            follow_redirects=False,
        )

    # -- state ------------------------------------------------------------
    def enabled(self) -> bool:
        return bool(self._enabled_fn())

    def base_url(self) -> str:
        return self._base_url

    # -- capabilities --------------------------------------------------------
    def capabilities(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "ollama.health",
                "method": "GET",
                "via": "adapter check",
                "available": self.enabled(),
                "verified": "Historical direct Ollama GET only; this adapter is not Dot-qualified.",
                "description": "Read-only health/version probe of the local Ollama server.",
            },
            {
                "id": "ollama.models",
                "method": "GET",
                "via": "adapter",
                "available": self.enabled(),
                "verified": "unverified",
                "description": "List locally installed models (GET /api/tags). Never downloads models.",
            },
            {
                "id": "ollama.generate",
                "method": "JOB",
                "job_kind": "ollama.generate",
                "available": self.enabled(),
                "verified": "unverified",
                "requires": "adapter enabled + per-job human PIN approval",
                "description": "Run a prompt against a user-selected local model as an approved job.",
            },
        ]

    # -- read-only operations -------------------------------------------------
    async def check_health(self) -> AdapterStatus:
        if not self.enabled():
            return self._record(AdapterStatus(
                health=AdapterHealth.DISABLED,
                detail={"reason": "adapter is disabled; enable it in Settings"},
            ))
        import time as _time

        started = _time.monotonic()

        def _unreachable(exc: Exception) -> AdapterStatus:
            detail = {
                "base_url": self.base_url(),
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed_seconds": round(_time.monotonic() - started, 3),
            }
            return self._record(AdapterStatus(health=AdapterHealth.UNREACHABLE, detail=detail))

        try:
            response = await self._http.get(
                f"{self.base_url()}/api/version",
                timeout=self.settings.ollama_health_timeout_seconds,
            )
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError as exc:
                return _unreachable(AdapterProtocolError(f"health response is not valid JSON: {exc}"))
            # SW-036: strict shape validation — a malformed response is a
            # controlled, reported failure, never an AttributeError and never
            # silently accepted.
            if not isinstance(data, dict):
                return _unreachable(AdapterProtocolError(
                    f"health response must be a JSON object, got {type(data).__name__}"))
            version = data.get("version")
            if not isinstance(version, str) or not version:
                return _unreachable(AdapterProtocolError(
                    f"health response missing a non-empty string 'version' field "
                    f"(got {version!r})"))
            detail = {"version": version, "base_url": self.base_url(),
                      "elapsed_seconds": round(_time.monotonic() - started, 3)}
            if self._db is not None:
                audit(self._db, actor="system", action="adapter.ollama.health", detail=detail)
            return self._record(AdapterStatus(health=AdapterHealth.HEALTHY, detail=detail))
        except (httpx.HTTPError, AdapterProtocolError) as exc:
            return _unreachable(exc)

    @property
    def _db(self):
        """Attached Database (or None) used only for audit records."""
        return getattr(self, "_db_ref", None)

    def attach_db(self, db) -> None:
        """Wire the database for audit records (called at app assembly)."""
        self._db_ref = db

    async def list_models(self) -> list[str]:
        if not self.enabled():
            raise AdapterError("Ollama adapter is disabled; enable it in Settings")
        try:
            response = await self._http.get(f"{self.base_url()}/api/tags", timeout=5.0)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AdapterError(f"model discovery failed: {type(exc).__name__}: {exc}") from exc
        # SW-037: strict response shape; malformed answers are controlled errors.
        if not isinstance(data, dict):
            raise AdapterProtocolError(
                f"model discovery response must be a JSON object, got {type(data).__name__}")
        models = data.get("models")
        if models is None:
            raise AdapterProtocolError("model discovery response is missing the 'models' field")
        if not isinstance(models, list):
            raise AdapterProtocolError(
                f"'models' must be a JSON array, got {type(models).__name__}")
        names: list[str] = []
        for entry in models:
            if not isinstance(entry, dict):
                raise AdapterProtocolError(
                    f"each model entry must be an object, got {type(entry).__name__}")
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                raise AdapterProtocolError("a model entry is missing a non-empty string 'name'")
            names.append(name.strip())
        return sorted(set(names))

    # -- approved inference ------------------------------------------------------
    async def generate(
        self, *, model: str, prompt: str, system: str | None = None,
        options: dict[str, Any] | None = None, timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        if not self.enabled():
            raise AdapterError("Ollama adapter is disabled")
        body: dict[str, Any] = {"model": model, "prompt": prompt, "stream": False}
        if system:
            body["system"] = system
        if options:
            body["options"] = options
        try:
            response = await self._http.post(
                f"{self.base_url()}/api/generate",
                json=body,
                timeout=timeout_seconds or self.settings.ollama_job_timeout_seconds,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            raise AdapterError(f"Ollama inference timed out: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise AdapterError(
                f"Ollama returned HTTP {exc.response.status_code}: "
                f"{exc.response.text[:200]}"
            ) from exc
        except (httpx.HTTPError, AdapterProtocolError, ValueError) as exc:
            raise AdapterError(f"Ollama inference failed: {type(exc).__name__}: {exc}") from exc
        # SW-052: strict validation — an incomplete or malformed generation
        # response is a controlled failure, not a half-empty success.
        if not isinstance(data, dict):
            raise AdapterProtocolError(
                f"generation response must be a JSON object, got {type(data).__name__}")
        out_model = data.get("model")
        if not isinstance(out_model, str) or not out_model:
            raise AdapterProtocolError(
                f"generation response missing a string 'model' (got {out_model!r})")
        out_response = data.get("response")
        if not isinstance(out_response, str):
            raise AdapterProtocolError(
                f"generation response missing a string 'response' (got {out_response!r})")
        done = data.get("done")
        if done is not True:
            raise AdapterProtocolError(
                f"generation response not complete (done={done!r}); refusing to "
                f"present a partial inference as a result")
        eval_count = data.get("eval_count")
        if eval_count is not None and not isinstance(eval_count, int):
            raise AdapterProtocolError(f"'eval_count' must be an integer or null (got {eval_count!r})")
        return {
            "model": out_model,
            "response": out_response,
            "done": True,
            "total_duration_ns": data.get("total_duration"),
            "eval_count": eval_count,
        }

    # -- job spec -------------------------------------------------------------
    def job_spec(self) -> TaskSpec:
        adapter = self
        max_prompt = self.settings.ollama_max_prompt_chars
        default_timeout = self.settings.ollama_job_timeout_seconds

        def validate(payload: dict[str, Any]) -> dict[str, Any]:
            model = payload.get("model")
            if not isinstance(model, str) or not MODEL_NAME_RE.fullmatch(model):
                raise PayloadError("payload.model must be a valid Ollama model name")
            prompt = payload.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                raise PayloadError("payload.prompt must be a non-empty string")
            if len(prompt) > max_prompt:
                raise PayloadError(f"payload.prompt exceeds {max_prompt} characters")
            normalized: dict[str, Any] = {"model": model.strip(), "prompt": prompt}
            system = payload.get("system")
            if system is not None:
                if not isinstance(system, str) or len(system) > 4000:
                    raise PayloadError("payload.system must be a string of at most 4000 characters")
                normalized["system"] = system
            options = payload.get("options")
            if options is not None:
                # SW-023: generation parameters are bounded so an agent (or a
                # typo) cannot ask the local model runtime for unbounded work.
                if not isinstance(options, dict):
                    raise PayloadError("payload.options must be an object")
                normalized["options"] = validate_generation_options(options)
            return normalized

        async def run(ctx: JobContext) -> dict[str, Any]:
            payload = ctx.payload
            # Re-check allowlist at execution time (adapter may be disabled
            # between submission and approval).
            if not adapter.enabled():
                raise AdapterError("Ollama adapter was disabled before this job ran")
            names = await adapter.list_models()
            if payload["model"] not in names:
                raise AdapterError(
                    f"model {payload['model']!r} is not installed locally; "
                    f"available: {', '.join(names) if names else '(none)'}"
                )
            await ctx.checkpoint()
            result = await adapter.generate(
                model=payload["model"],
                prompt=payload["prompt"],
                system=payload.get("system"),
                options=payload.get("options"),
            )
            await ctx.checkpoint()
            if adapter._db is not None:
                audit(adapter._db, actor="system", action="job.ollama.generate",
                      detail={"job_id": ctx.job_id, "model": payload["model"]})
            return result

        return TaskSpec(
            kind="ollama.generate",
            title="Ollama inference (approved)",
            description="Runs a prompt on a user-selected, locally installed Ollama "
                        "model. Requires the adapter to be enabled and every "
                        "execution to be released by a human approval PIN.",
            default_timeout_seconds=max(10.0, default_timeout),
            requires_approval=True,
            approval_notice="Inference jobs run a prompt on a local model and consume "
                            "local compute; approve deliberately.",
            enabled_fn=adapter.enabled,
            disabled_message="Ollama adapter is disabled; enable it in Settings first",
            validate_fn=validate,
            run_fn=run,
        )

    async def shutdown(self) -> None:
        if self._owns_client:
            await self._http.aclose()
