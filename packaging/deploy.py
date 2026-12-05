"""Foreground, per-release deployment. No service manager, shell or global pip."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import venv

ROOT = Path(__file__).absolute().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from samwise_companion import config  # noqa: E402
from samwise_companion.version import APP_ID, __version__  # noqa: E402

ENV = ROOT / "venv"
PY = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
RECEIPT = ENV / ".samwise-install.json"
DATA_FILES = {
    config.DATA_DIR_MARKER, "samwise.db", "samwise.db-wal", "samwise.db-shm",
    "samwise.db-journal", "setup-token.txt", "settings.json",
}


class Refused(ValueError):
    pass


def real_path(path: Path) -> Path:
    """Reject ambiguous absolute paths and symlink/reparse traversal *before* resolve."""
    if not path.is_absolute() or ".." in path.parts or path.anchor.startswith("\\\\"):
        raise Refused(f"expected a local absolute path without '..': {path}")
    for node in (*reversed(path.parents), path):
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise Refused(f"refusing linked or reparse path: {node}")
    return path


def data_path() -> Path:
    if "SAMWISE_DATA_DIR" in os.environ and not os.environ["SAMWISE_DATA_DIR"].strip():
        raise Refused("SAMWISE_DATA_DIR must not be empty")
    path = real_path(config.resolve_data_dir())
    home = Path.home()
    if (path == home or path in home.parents or path == ROOT or path in ROOT.parents
            or ROOT in path.parents or path == Path(tempfile.gettempdir())):
        raise Refused(f"refusing home, system temp root, or overlapping release/data path: {path}")
    if os.name == "nt":
        protected = [Path(p) for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)",
                                         "ProgramData") if (p := os.environ.get(key))]
    else:
        protected = [Path("/") / name for name in (
            "etc", "usr", "var", "boot", "bin", "sbin", "lib", "lib32", "lib64", "libx32",
            "opt", "proc", "sys", "dev", "run",
        )]
    if any(path == p or p in path.parents for p in protected) or path.parent == path:
        raise Refused(f"refusing system data directory: {path}")
    return path


def expected_receipt() -> dict:
    return {"app": APP_ID, "kind": "venv", "schema": 1, "path": str(ENV),
            "version": __version__, "python": list(sys.version_info[:2]),
            "requirements_sha256": hashlib.sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()}


def installed(*, exact: bool) -> bool:
    real_path(ENV)
    if not ENV.exists():
        return False
    real_path(RECEIPT)
    if (not ENV.is_dir() or not RECEIPT.is_file() or RECEIPT.stat().st_size > 8192
            or RECEIPT.stat().st_nlink != 1):
        raise Refused(f"refusing unmanaged virtual environment: {ENV}")
    if os.name == "nt":
        from samwise_companion._windows_private import check_private
        check_private(ENV)
        check_private(RECEIPT)
    elif any(p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077 for p in (ENV, RECEIPT)):
        raise Refused("refusing non-private installation or receipt")
    try:
        receipt = json.loads(RECEIPT.read_bytes())
    except (ValueError, UnicodeError) as exc:
        raise Refused(f"invalid installation receipt: {RECEIPT}") from exc
    expected = expected_receipt()
    if not isinstance(receipt, dict) or any(
        receipt.get(key) != expected[key] for key in ("app", "kind", "schema", "path")
    ):
        raise Refused(f"refusing unmanaged virtual environment: {ENV}")
    if exact:
        if receipt != expected or not real_path(PY).is_file() or not real_path(ENV / "pyvenv.cfg").is_file():
            raise Refused("runtime, dependencies or release changed; install in a fresh sibling release")
    return True


def wheel_dir(value: str | None) -> Path | None:
    if value is None:
        return None
    if not value.strip():
        raise Refused("offline installation requires a local wheelhouse")
    path = real_path(Path(value).expanduser().absolute())
    if not path.is_dir() or not any(path.glob("*.whl")):
        raise Refused(f"offline wheelhouse absent or contains no wheels: {path}")
    return path


def install(wheels: str | None) -> None:
    data = config.validate_data_dir(data_path())
    already = installed(exact=True)
    offline = wheel_dir(wheels)
    # Never run pip or create/remove a venv until shared data validation succeeds.
    config.ensure_data_dir(config.Settings(data_dir=data))
    if already:
        print(f"{APP_ID} {__version__} already installed; data: {data}")
        return
    ENV.mkdir(mode=0o700)  # exclusive; never adopt an existing environment
    try:
        venv.EnvBuilder(with_pip=True, symlinks=False).create(ENV)
        pip = [str(PY), "-I", "-m", "pip", "--disable-pip-version-check", "--no-input",
               "--no-cache-dir", "--require-virtualenv"]
        args = ["install", "--only-binary=:all:"]
        if offline:
            args.extend(["--no-index", "--find-links", str(offline)])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PIP_", "PYTHON"))}
        env["PIP_CONFIG_FILE"] = os.devnull
        subprocess.run(pip + args + ["-r", str(ROOT / "requirements.txt")], check=True, env=env)
        subprocess.run(pip + ["check"], check=True, env=env)
        fd = os.open(RECEIPT, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(expected_receipt(), fh, sort_keys=True)
    except BaseException:
        # This invocation created this directory exclusively; data is never removed.
        shutil.rmtree(ENV)
        raise
    print(f"Installed {APP_ID} {__version__}; data: {data}. Start with the foreground launcher.")


def safe_purge_entries(path: Path) -> list[Path]:
    config.validate_owned_data_dir(path)
    files = []
    for entry in path.iterdir():
        if (entry.name not in DATA_FILES or not real_path(entry).is_file()
                or entry.stat().st_nlink != 1):
            raise Refused(f"unexpected data entry; inspect it yourself, nothing removed: {entry}")
        files.append(entry)
    # Leave the ownership receipt until all other app files are gone.
    return sorted(files, key=lambda p: p.name == config.DATA_DIR_MARKER)


def import_backup(source: Path) -> None:
    """Import a trusted, stopped schema-2 snapshot; never adopt its directory."""
    data = config.validate_data_dir(data_path(), require_marker=True)
    dest = data / "samwise.db"
    source = real_path(source)
    if not source.is_file() or source.parent == data:
        raise Refused("select an explicit, standalone database backup outside the new data directory")
    if any(os.path.lexists(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise Refused("backup has SQLite sidecars; use a standalone snapshot from a clean shutdown")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not {"meta", "jobs", "messages", "approval_requests", "sessions"} <= names:
            raise Refused("backup is not a supported Samwise database")
        if db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() != ("2",):
            raise Refused("backup is not Samwise schema 2")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise Refused("SQLite quick_check failed; not importing")
    def digest(path):
        with path.open("rb") as fh:
            return hashlib.file_digest(fh, "sha256").digest()
    before = digest(source)
    if dest.exists():
        if (not any(os.path.lexists(str(dest) + s) for s in ("-wal", "-shm", "-journal"))
                and digest(dest) == before):
            print("Identical database already imported.")
            return
        raise Refused("destination database exists and differs or is active; will not overwrite")
    if {p.name for p in data.iterdir()} != {config.DATA_DIR_MARKER}:
        raise Refused("import requires a newly initialized data directory; unexpected contents")
    fd, name = tempfile.mkstemp(prefix=".import-", dir=data)
    staging = Path(name)
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        if digest(staging) != before:
            raise Refused("backup changed while copying; no database imported")
        os.link(staging, dest)  # Atomic, same volume, no clobber on either OS.
    finally:
        staging.unlink(missing_ok=True)
    print("Imported a copy; source preserved. Review settings before starting.")


def uninstall(purge: bool) -> None:
    present = installed(exact=False)
    data = data_path() if purge else None
    files = []
    if data is not None and data.exists():
        files = safe_purge_entries(data)
        confirm = os.environ.get("SAMWISE_CONFIRM_PURGE")
        if confirm is None and sys.stdin.isatty():
            confirm = input(f"Type the exact data path to delete {data}: ")
        if confirm != str(data):
            raise Refused("purge confirmation did not match; nothing removed")
    if present:
        # Refuse to descend into volumes attached beneath an otherwise valid
        # environment. Ordinary venv symlinks are unlinked, never traversed.
        def raise_error(exc):
            raise exc
        device = ENV.stat().st_dev
        if ENV.is_mount():
            raise Refused("refusing to remove a mounted virtual environment")
        for parent, directories, _ in os.walk(ENV, topdown=True, onerror=raise_error, followlinks=False):
            for name in directories.copy():
                child = Path(parent) / name
                entry = child.lstat()
                if stat.S_ISLNK(entry.st_mode):
                    directories.remove(name)
                elif (getattr(entry, "st_file_attributes", 0) & 0x400 or child.is_mount()
                      or entry.st_dev != device):
                    raise Refused(f"refusing mounted or reparse directory in runtime: {child}")
        shutil.rmtree(ENV)
    if files:
        for path in files:
            path.unlink()
        data.rmdir()
    print(f"Removed managed runtime (if present); data {'purged (if present)' if purge else 'preserved'}.")


def render_unit(release: str, data: str) -> str:
    """Systemd literals, not shell arguments. Reject syntax outside our supported subset."""
    def literal(path: str) -> str:
        if (not path.startswith("/") or not re.fullmatch(r"[a-zA-Z0-9 /_.%&-]+", path)
                or path.endswith(" ") or ".." in path.split("/")):
            raise Refused("unit paths must be absolute POSIX paths using ASCII letters, digits, "
                          "space, '_', '.', '/', '-', '&' or '%', without trailing space or '..'")
        return path.replace("%", "%%")
    replacements = {"__APP_DIR__": literal(release), "__DATA_DIR__": literal(data)}
    template = (ROOT / "packaging" / "samwise-companion.service").read_text(encoding="utf-8")
    return re.sub("__APP_DIR__|__DATA_DIR__", lambda m: replacements[m[0]], template)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"{APP_ID} {__version__}")
    commands = parser.add_subparsers(dest="action", required=True)
    inst = commands.add_parser("install")
    inst.add_argument("--wheelhouse", default=os.environ.get("SAMWISE_WHEELHOUSE"),
                      help="install offline, exclusively from this wheel directory")
    inst.add_argument("--print-systemd-unit", action="store_true",
                      help="render the unit to stdout only; does not install anything")
    commands.add_parser("check-run", help="return the validated per-release interpreter path")
    commands.add_parser("import-backup", help="import a trusted offline schema-2 database copy").add_argument(
        "database", type=Path)
    commands.add_parser("uninstall").add_argument("--purge-data", action="store_true")
    for sub in commands.choices.values():
        sub.add_argument("--version", action="version", version=f"{APP_ID} {__version__}")
    args = parser.parse_args(argv)
    try:
        real_path(ROOT)
        if args.action == "check-run":
            if not installed(exact=True):
                raise Refused("not installed; run the installer for this release first")
            config.validate_owned_data_dir(data_path())
            print(PY)
        elif args.action == "uninstall":
            uninstall(args.purge_data)
        elif args.action == "import-backup":
            import_backup(args.database)
        elif args.print_systemd_unit:
            print(render_unit(str(ROOT), str(data_path())), end="")
        else:
            install(args.wheelhouse)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"{APP_ID}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
