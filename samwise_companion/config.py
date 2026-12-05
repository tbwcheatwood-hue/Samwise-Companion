"""Application configuration — one authoritative resolver (SW-006, SW-008).

Resolution order (highest wins), documented and enforced in one place:

1. Explicit call-site arguments (``data_dir``, ``port``, ``overrides``)
2. Environment variables (``SAMWISE_*``)
3. ``settings.json`` inside the *resolved* data directory
4. Built-in defaults (safe for a localhost proof-of-concept)

The data directory itself is resolved first (argument > ``SAMWISE_DATA_DIR`` >
``~/.local/share/samwise-companion``) so that ``settings.json`` discovery works
identically for direct launch, ``run.sh`` and systemd, with or without an
explicit ``SAMWISE_DATA_DIR``. The default is computed at call time — never at
import time (SW-006 regression).

Every numeric field is validated before any worker starts (SW-008): finite,
non-negative, bounded where appropriate, and cross-consistent (retry backoff,
timeouts, lease vs heartbeat). Validation errors name the field, the constraint
and the offending value.
"""

from __future__ import annotations

import json
import math
import os
import stat
from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

from samwise_companion.version import APP_ID

DEFAULT_PORT = 8787
DEFAULT_BODY_LIMIT_BYTES = 262_144  # 256 KiB, ample for lab payloads
#: Loopback hostnames that a browser on the same machine may present.
TRUSTED_HOSTNAMES = ("127.0.0.1", "localhost")
#: Hard caps applied after validation (defense against absurd-but-positive values).
HARD_CAPS = {
    "max_body_bytes": 16 * 1024 * 1024,
    "session_ttl_seconds": 90 * 24 * 3600,
    "session_max_active": 4096,
    "job_poll_seconds": 5.0,
    "job_backoff_base_seconds": 60.0,
    "job_backoff_max_seconds": 3600.0,
    "job_timeout_min_seconds": 60.0,
    "job_timeout_max_seconds": 3600.0,
    "job_max_attempts": 20,
    "job_lease_seconds": 600.0,
    "max_concurrent_jobs": 64,
    "approval_ttl_seconds": 24 * 3600,
    "ollama_health_timeout_seconds": 30.0,
    "ollama_job_timeout_seconds": 1800.0,
    "ollama_max_prompt_chars": 1_000_000,
    "kayock_voice_timeout_seconds": 300.0,
    "kayock_voice_max_chars": 100_000,
    "kayock_audio_retention_seconds": 30 * 24 * 3600,
}


class SettingsError(RuntimeError):
    """Raised when configuration values are invalid, contradictory or unsafe."""


@dataclass(slots=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    #: ``None`` means "resolve at call time" (never frozen at import, SW-006).
    data_dir: Path | None = None

    # HTTP hardening
    max_body_bytes: int = DEFAULT_BODY_LIMIT_BYTES
    session_cookie: str = "samwise_session"
    session_ttl_seconds: int = 7 * 24 * 3600
    session_max_active: int = 256  # cap against cookieless-client flooding (SW-013)

    # Job engine
    job_max_attempts: int = 3
    job_poll_seconds: float = 0.25
    job_backoff_base_seconds: float = 1.0
    job_backoff_max_seconds: float = 30.0
    job_timeout_min_seconds: float = 1.0
    job_timeout_max_seconds: float = 600.0
    #: Worker-lease duration; leases are renewed by the sweeper heartbeat
    #: (renewal interval = lease / 3). Recovery only reclaims jobs whose lease
    #: has expired (SW-003).
    job_lease_seconds: float = 30.0
    #: Ceiling on simultaneously executing jobs in one worker process (SW-012).
    max_concurrent_jobs: int = 4

    # Human approvals (SW-001)
    #: Approval requests expire if not decided within this window.
    approval_ttl_seconds: int = 900

    # Ollama adapter
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_enabled: bool = False
    ollama_health_timeout_seconds: float = 3.0
    ollama_job_timeout_seconds: float = 120.0
    ollama_max_prompt_chars: int = 8000

    # Kayock Voice (remote synthesis; local Windows playback is opt-in)
    kayock_voice_url: str = "http://10.0.0.45:8768/v1"
    kayock_voice_default_voice: str = "federation_computer"
    kayock_voice_model: str = "tts-1"
    kayock_voice_timeout_seconds: float = 60.0
    kayock_voice_max_chars: int = 20_000
    kayock_auto_play_enabled: bool = False
    kayock_audio_retention_seconds: int = 7 * 24 * 3600

    # ------------------------------------------------------------------
    @property
    def resolved_data_dir(self) -> Path:
        """The data directory, resolved at call time (default under HOME)."""
        if self.data_dir is not None:
            return Path(self.data_dir).expanduser()
        return resolve_data_dir()

    @property
    def db_path(self) -> Path:
        return self.resolved_data_dir / "samwise.db"

    @property
    def heartbeat_interval_seconds(self) -> float:
        """Lease renewal interval; always strictly below the lease itself."""
        return self.job_lease_seconds / 3.0

    @property
    def trusted_origins(self) -> tuple[str, ...]:
        """Origins that may POST to this app (same-machine browser only)."""
        origins = {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}
        hostname = self.host.lower()
        if hostname in TRUSTED_HOSTNAMES and hostname not in ("", "127.0.0.1", "localhost"):
            origins.add(f"http://{hostname}:{self.port}")
        return tuple(sorted(origins))

    def clamp_timeout(self, seconds: float | None, default: float) -> float:
        if seconds is None:
            return default
        return float(min(max(seconds, self.job_timeout_min_seconds), self.job_timeout_max_seconds))


_BOOL_TRUE = {"1", "true", "yes", "on", "enable", "enabled"}
_BOOL_FALSE = {"0", "false", "no", "off", "disable", "disabled"}


def parse_strict_bool(value: object, key: str = "value") -> bool:
    """Strict boolean parsing (SW-048): unknown values raise, never coerce to False."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in _BOOL_TRUE:
        return True
    if text in _BOOL_FALSE:
        return False
    raise SettingsError(
        f"{key}: expected a boolean (true/false/1/0/yes/no/on/off), got {value!r}"
    )


def _reject_non_finite_constant(token: str):
    """json parse_constant hook (SW-032): refuse NaN/Infinity in any JSON input."""
    raise ValueError(f"non-finite number {token} is not accepted in JSON configuration")


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON object key")
    return obj


def _apply_override(settings: Settings, key: str, value: object) -> None:
    """Apply a single override, coercing types to the dataclass field."""
    if key.startswith("_"):
        return  # documentation/comment keys in settings.json
    valid = {f.name for f in fields(Settings)}
    if key not in valid:
        raise SettingsError(f"unknown setting {key!r}")
    current = getattr(settings, key)
    if isinstance(current, bool):
        coerced = parse_strict_bool(value, key)
    elif isinstance(current, int):
        # SW-033: fractional values are rejected, never silently truncated
        # (int(1.9) == 1 hid misconfiguration).
        if isinstance(value, bool):
            raise SettingsError(f"{key}: expected an integer, got a boolean {value!r}")
        try:
            as_float = float(value)
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"{key}: expected an integer, got {value!r}") from exc
        if not math.isfinite(as_float):
            raise SettingsError(f"{key}: expected a finite integer")
        if as_float != int(as_float):
            raise SettingsError(
                f"{key}: must be a whole number; {value!r} has a fractional part "
                f"(silently truncating it would hide a configuration mistake)"
            )
        coerced = int(as_float)
    elif isinstance(current, float):
        try:
            coerced = float(value)
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"{key}: expected a number, got {value!r}") from exc
    elif isinstance(current, Path) or current is None and key == "data_dir":
        coerced = Path(str(value)).expanduser() if value else None
    else:
        coerced = str(value)
    setattr(settings, key, coerced)


def validate_settings(settings: Settings) -> None:
    """Validate every field; raise :class:`SettingsError` with actionable text."""
    for field in fields(Settings):
        value = getattr(settings, field.name)
        default = field.default
        if isinstance(default, bool):
            valid = isinstance(value, bool)
        elif isinstance(default, int):
            valid = type(value) is int
        elif isinstance(default, float):
            valid = type(value) in (int, float)
        elif isinstance(default, str):
            valid = isinstance(value, str)
        else:
            continue
        if not valid:
            raise SettingsError(f"{field.name}: invalid value type; expected {type(default).__name__}")
    if settings.host.lower() != "127.0.0.1":
        # The mission is localhost-only; refuse anything else outright.
        raise SettingsError(
            f"host ({settings.host!r}) must be '127.0.0.1': Samwise Companion "
            f"binds to the loopback interface only and is never network-exposed"
        )
    if not 1 <= settings.port <= 65535:
        raise SettingsError(f"port ({settings.port}) must be between 1 and 65535")

    def check(name: str, value: float | int, *, lo: float, hi: float, positive_only: bool = False) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            raise SettingsError(f"{name} ({value!r}) must be a finite number")
        if value < lo or (positive_only and value <= 0) or value > hi:
            hint = f"> {lo}" if positive_only else f">= {lo}"
            raise SettingsError(f"{name} ({value!r}) must be {hint} and <= {hi}")

    check("max_body_bytes", settings.max_body_bytes, lo=1024, hi=HARD_CAPS["max_body_bytes"])
    check("session_ttl_seconds", settings.session_ttl_seconds, lo=300, hi=HARD_CAPS["session_ttl_seconds"])
    check("session_max_active", settings.session_max_active, lo=16, hi=HARD_CAPS["session_max_active"])
    check("job_poll_seconds", settings.job_poll_seconds, lo=0.01, hi=HARD_CAPS["job_poll_seconds"])
    check("job_backoff_base_seconds", settings.job_backoff_base_seconds,
          lo=0.01, hi=HARD_CAPS["job_backoff_base_seconds"])
    check("job_backoff_max_seconds", settings.job_backoff_max_seconds,
          lo=0.01, hi=HARD_CAPS["job_backoff_max_seconds"])
    check("job_timeout_min_seconds", settings.job_timeout_min_seconds,
          lo=0.05, hi=HARD_CAPS["job_timeout_min_seconds"])
    check("job_timeout_max_seconds", settings.job_timeout_max_seconds,
          lo=0.05, hi=HARD_CAPS["job_timeout_max_seconds"])
    check("job_max_attempts", settings.job_max_attempts, lo=1, hi=HARD_CAPS["job_max_attempts"])
    check("job_lease_seconds", settings.job_lease_seconds, lo=1.0, hi=HARD_CAPS["job_lease_seconds"])
    check("max_concurrent_jobs", settings.max_concurrent_jobs, lo=1, hi=HARD_CAPS["max_concurrent_jobs"])
    check("approval_ttl_seconds", settings.approval_ttl_seconds, lo=60, hi=HARD_CAPS["approval_ttl_seconds"])
    check("ollama_health_timeout_seconds", settings.ollama_health_timeout_seconds,
          lo=0.5, hi=HARD_CAPS["ollama_health_timeout_seconds"])
    check("ollama_job_timeout_seconds", settings.ollama_job_timeout_seconds,
          lo=1.0, hi=HARD_CAPS["ollama_job_timeout_seconds"])
    check("ollama_max_prompt_chars", settings.ollama_max_prompt_chars,
          lo=1, hi=HARD_CAPS["ollama_max_prompt_chars"])
    check("kayock_voice_timeout_seconds", settings.kayock_voice_timeout_seconds,
          lo=1, hi=HARD_CAPS["kayock_voice_timeout_seconds"])
    check("kayock_voice_max_chars", settings.kayock_voice_max_chars,
          lo=1, hi=HARD_CAPS["kayock_voice_max_chars"])
    check("kayock_audio_retention_seconds", settings.kayock_audio_retention_seconds,
          lo=60, hi=HARD_CAPS["kayock_audio_retention_seconds"])

    # Cross-field relationships (SW-008)
    if settings.job_backoff_max_seconds < settings.job_backoff_base_seconds:
        raise SettingsError(
            f"job_backoff_max_seconds ({settings.job_backoff_max_seconds}) must be "
            f">= job_backoff_base_seconds ({settings.job_backoff_base_seconds})"
        )
    if settings.job_timeout_max_seconds < settings.job_timeout_min_seconds:
        raise SettingsError(
            f"job_timeout_max_seconds ({settings.job_timeout_max_seconds}) must be "
            f">= job_timeout_min_seconds ({settings.job_timeout_min_seconds})"
        )
    if settings.job_lease_seconds < max(settings.job_poll_seconds * 4, 1.0):
        raise SettingsError(
            f"job_lease_seconds ({settings.job_lease_seconds}) must be >= four poll "
            f"intervals ({settings.job_poll_seconds * 4}) so a live lease is not "
            f"mistaken for an abandoned one"
        )

    import re
    if not re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?/?",
                        settings.ollama_base_url, re.ASCII):
        raise SettingsError("ollama_base_url must be a plain loopback origin with optional port")
    try:
        if urlsplit(settings.ollama_base_url).port == 0:
            raise ValueError
    except ValueError as exc:
        raise SettingsError("ollama_base_url: invalid port") from exc
    from samwise_companion.voice import validate_endpoint
    try:
        validate_endpoint(settings.kayock_voice_url)
    except ValueError as exc:
        raise SettingsError(str(exc)) from exc


def resolve_data_dir(*, explicit: str | Path | None = None) -> Path:
    """Resolve the data directory: explicit arg > ``SAMWISE_DATA_DIR`` > default.

    This is the single authoritative resolver used by every launch path
    (``python -m samwise_companion``, ``run.sh``, systemd, tests).
    """
    if explicit is not None:
        return Path(explicit).expanduser()
    env_dir = os.environ.get("SAMWISE_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / APP_ID
    return Path.home() / ".local" / "share" / APP_ID


def load_settings(
    *,
    data_dir: str | Path | None = None,
    port: int | None = None,
    overrides: dict[str, object] | None = None,
) -> Settings:
    """Build validated :class:`Settings` (precedence: args > env > file > defaults).

    ``data_dir``/``port``/``overrides`` are explicit in-code overrides (used by
    tests and embedders). When ``data_dir`` is not given it is resolved via
    :func:`resolve_data_dir` so ``settings.json`` discovery works the same way
    for every launch mechanism.
    """
    settings = Settings()

    # 1. settings.json from the RESOLVED data directory (works without env)
    resolved_dir = resolve_data_dir(explicit=(overrides or {}).get("data_dir", data_dir))
    settings.data_dir = resolved_dir
    _check_location(resolved_dir)
    cfg_file = resolved_dir / "settings.json"
    if _plain_file(cfg_file):
        validate_owned_data_dir(resolved_dir)
        try:
            stored = json.loads(cfg_file.read_text(encoding="utf-8"),
                                object_pairs_hook=_unique_object,
                                parse_constant=_reject_non_finite_constant)
        except (OSError, ValueError) as exc:
            raise SettingsError(f"cannot read {cfg_file}: {exc}") from exc
        # SW-047: anything other than a JSON object is a configuration error,
        # never a silent fall-back to defaults.
        if not isinstance(stored, dict):
            raise SettingsError(
                f"{cfg_file} must contain a JSON object with setting keys; got "
                f"{type(stored).__name__} — refusing to silently ignore it"
            )
        for key, value in stored.items():
            if key == "data_dir":
                raise SettingsError("settings.json cannot redirect data_dir")
            _apply_override(settings, key, value)

    # 2. environment variables (override the file)
    env_map = {
        "SAMWISE_DATA_DIR": "data_dir",
        "SAMWISE_PORT": "port",
        "SAMWISE_HOST": "host",
        "SAMWISE_OLLAMA_URL": "ollama_base_url",
        "SAMWISE_OLLAMA_ENABLED": "ollama_enabled",
        "SAMWISE_MAX_BODY_BYTES": "max_body_bytes",
        "SAMWISE_KAYOCK_VOICE_URL": "kayock_voice_url",
        "SAMWISE_KAYOCK_VOICE": "kayock_voice_default_voice",
        "SAMWISE_KAYOCK_AUTO_PLAY": "kayock_auto_play_enabled",
    }
    for env_key, attr in env_map.items():
        raw = os.environ.get(env_key)
        if raw:
            _apply_override(settings, attr, raw)

    # 3. explicit call-site arguments (highest priority)
    if data_dir is not None:
        settings.data_dir = Path(data_dir).expanduser()
    if port is not None:
        _apply_override(settings, "port", port)
    if overrides:
        for key, value in overrides.items():
            _apply_override(settings, key, value)

    validate_settings(settings)
    return settings


DATA_DIR_MARKER = ".samwise-companion-data"


def _linked(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _check_location(directory: Path) -> Path:
    if not directory.is_absolute() or ".." in directory.parts or str(directory).startswith("\\\\"):
        raise SettingsError("data_dir must be an absolute local path without traversal or UNC")
    if os.name == "nt":
        import ntpath
        if any(":" in part or part.endswith((" ", ".")) or
               getattr(ntpath, "isreserved", lambda x: Path(x).is_reserved())(part)
               for part in directory.parts[1:]):
            raise SettingsError("data_dir must not use a Windows device, stream or alias")
    home = Path.home()
    release = Path(__file__).resolve().parents[1]
    if (directory == Path(directory.anchor) or home.is_relative_to(directory)
            or release.is_relative_to(directory) or directory.is_relative_to(release)):
        raise SettingsError("refusing root, home, or overlapping release as data_dir")
    if os.name == "nt":
        protected = [Path(p) for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
                     if (p := os.environ.get(key))]
    else:
        protected = [Path("/") / name for name in
                     ("etc", "usr", "var", "boot", "bin", "sbin", "lib", "lib32", "lib64", "libx32",
                      "opt", "proc", "sys", "dev", "run")]
    if any(directory.is_relative_to(path) for path in protected):
        raise SettingsError("refusing a system directory as data_dir")
    for path in (*reversed(directory.parents), directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            break
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise SettingsError(f"symlink, reparse point or non-directory in data_dir: {path}")
        if os.name != "nt" and path != directory and (
                info.st_uid not in (0, os.getuid()) or
                info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise SettingsError(f"data_dir ancestor is controlled by other users: {path}")
    return directory


def _private(path: Path, info) -> None:
    if os.name == "nt":
        from ._windows_private import check_private
        try:
            check_private(path)
        except (ValueError, OSError) as exc:
            raise SettingsError(f"{path}: cannot verify private Windows ACL: {exc}") from exc
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SettingsError(f"{path}: current-user ownership and private permissions required")


def _plain_file(path: Path, *, private=False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SettingsError(f"refusing linked or non-regular file: {path}")
    if private:
        _private(path, info)
    return True


def _marker_document(directory: Path):
    return {"schema": 1, "app": APP_ID, "kind": "data", "path": str(directory.resolve(strict=True))}


def validate_owned_data_dir(directory: Path) -> Path:
    """Read-only check. Never adopt a legacy directory, edit modes or mint a marker."""
    directory = _check_location(Path(directory))
    _private(directory, directory.lstat())
    marker = directory / DATA_DIR_MARKER
    if not _plain_file(marker, private=True):
        raise SettingsError(f"unmarked data directory {directory}; choose a fresh directory")
    try:
        if marker.stat().st_size > 32768:
            raise ValueError
        # Compare parsed fields with types retained; True and 1.0 are not
        # valid schema versions, and repeated keys are not a valid marker.
        doc = json.loads(marker.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc != _marker_document(directory):
            raise ValueError
    except (OSError, ValueError, TypeError) as exc:
        raise SettingsError(f"invalid or misplaced data ownership marker: {marker}") from exc
    for name in ("settings.json", "setup-token.txt", "samwise.db", "samwise.db-wal", "samwise.db-shm",
                 "samwise.db-journal"):
        # POSIX SQLite may initially create sidecars under the process umask.
        # The private directory protects contents; require type/link checks.
        _plain_file(directory / name, private=(os.name == "nt" or name in {"settings.json", "setup-token.txt"}))
    return directory


def _exclusive_write(path: Path, content: str) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
        _private(path, os.fstat(fd))
        out.write(content)


def validate_data_dir(path: Path, *, require_marker: bool = False) -> Path:
    """Installer preflight: accept a safe absent leaf or an already-owned one."""
    directory = _check_location(Path(path))
    if not directory.exists():
        if require_marker:
            raise SettingsError(f"data ownership marker required: {directory}")
        return directory
    return validate_owned_data_dir(directory)


def ensure_data_dir(settings: Settings) -> Path:
    """Create/validate the data directory (0700) and write the ownership marker.

    The marker file makes the directory *identifiably* Samwise's (used by the
    uninstaller, SW-042) and proves initialization touched THIS directory.
    """
    directory = _check_location(settings.resolved_data_dir)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    except FileExistsError:
        return validate_owned_data_dir(directory)
    _private(directory, directory.lstat())
    _exclusive_write(directory / DATA_DIR_MARKER, json.dumps(_marker_document(directory)) + "\n")
    return validate_owned_data_dir(directory)


def write_default_settings_file(settings: Settings) -> Path:
    """Write a human-editable settings.json if absent (0600 permissions)."""
    path = validate_owned_data_dir(settings.resolved_data_dir) / "settings.json"
    if _plain_file(path, private=True):
        return path
    payload = {
        "port": settings.port,
        "ollama_base_url": settings.ollama_base_url,
        "ollama_enabled": settings.ollama_enabled,
        "ollama_max_prompt_chars": settings.ollama_max_prompt_chars,
        "max_body_bytes": settings.max_body_bytes,
        "_comment": "Samwise Companion settings. Keys mirror Settings fields. "
                    "Precedence: SAMWISE_* env > this file > defaults.",
    }
    _exclusive_write(path, json.dumps(payload, indent=2) + "\n")
    return path
