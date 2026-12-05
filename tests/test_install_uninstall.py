"""Deployment acceptance. Every executable release and data target is disposable."""

import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from samwise_companion.config import DATA_DIR_MARKER, Settings, ensure_data_dir
from samwise_companion.version import APP_ID, __version__

ROOT = Path(__file__).resolve().parents[1]
WIN = os.name == "nt"
pytestmark = pytest.mark.sw_install


@pytest.fixture
def box(tmp_path):
    root = tmp_path / "release with & spaces"
    root.mkdir()
    for folder in ("samwise_companion", "packaging", "skill"):
        shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("install", "run", "uninstall"):
        for ext in (".ps1", ".sh"):
            shutil.copyfile(ROOT / (name + ext), root / (name + ext))
    shutil.copyfile(ROOT / "requirements.txt", root / "requirements.txt")
    home = tmp_path / "home"
    home.mkdir()
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SAMWISE_", "PIP_", "PYTHON"))}
    env.update(HOME=str(home), USERPROFILE=str(home), TMP=str(scratch), TEMP=str(scratch),
               TMPDIR=str(scratch), PYTHON_BIN=sys.executable, SAMWISE_DATA_DIR=str(home / "data"))
    return root, env


def command(root, operation, *args):
    if WIN:
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(root / (operation + ".ps1")), *args]
    return ["bash", str(root / (operation + ".sh")), *args]


def call(box, operation, *args):
    root, env = box
    return subprocess.run(command(root, operation, *args), cwd=env["HOME"], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)


def ok(p):
    assert p.returncode == 0, (p.stdout + p.stderr)[-2000:]


def refused(p, reason):
    # A missing interpreter, shell parse error, or earlier unrelated refusal
    # must not count as enforcing this particular deployment safeguard.
    assert p.returncode == 1 and f"{APP_ID}: {reason}" in p.stderr, (p.returncode, p.stderr)


def test_sw074_bash_entrypoints_parse_and_execute(box):
    root, env = box
    bash = os.environ.get("SAMWISE_TEST_BASH")
    if not bash and WIN:
        git = shutil.which("git")
        if git:
            candidate = Path(git).resolve().parents[1] / "bin" / "bash.exe"
            if candidate.is_file():
                bash = str(candidate)
    if not bash and not WIN:
        bash = shutil.which("bash")
    if not bash:
        pytest.skip("Bash unavailable; byte-level shell release checks still run")

    def invoke(*args):
        return subprocess.run([bash, "--noprofile", "--norc", *args], cwd=root, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)

    for name in ("install", "uninstall", "run"):
        ok(invoke("-n", name + ".sh"))
        if name == "run":
            refused(invoke("run.sh"), "not installed; run the installer for this release first")
        else:
            p = invoke(name + ".sh", "--version")
            ok(p)
            assert p.stdout.strip() == f"{APP_ID} {__version__}"
    assert not (root / "venv").exists() and not Path(env["SAMWISE_DATA_DIR"]).exists()


def wheels():
    wh = os.environ.get("SAMWISE_TEST_WHEELHOUSE")
    if not wh or not Path(wh).is_dir():
        pytest.skip("set SAMWISE_TEST_WHEELHOUSE to a local wheelhouse for this interpreter/OS")
    return str(Path(wh).resolve())


def tool():
    spec = importlib.util.spec_from_file_location("_samwise_deploy_test", ROOT / "packaging" / "deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_version_read_from_canonical_module_even_if_changed(box):
    root, _ = box
    p = call(box, "install", "--version")
    ok(p)
    assert p.stdout.strip() == f"{APP_ID} {__version__}"
    version = root / "samwise_companion" / "version.py"
    version.write_text(version.read_text(encoding="utf-8").replace(
        f'__version__ = "{__version__}"', '__version__ = "9.8.7"'), encoding="utf-8")
    p = call(box, "uninstall", "--version")
    ok(p)
    assert p.stdout.strip() == f"{APP_ID} 9.8.7"


@pytest.mark.parametrize("kind", ["empty", "unrelated", "db-only", "legacy-marker"])
def test_unowned_destination_blocks_install_before_venv_or_marker(box, kind):
    root, env = box
    data = Path(env["SAMWISE_DATA_DIR"])
    data.mkdir(mode=0o700)
    for k, name in (("unrelated", "personal.txt"), ("db-only", "samwise.db"),
                    ("legacy-marker", DATA_DIR_MARKER)):
        if kind == k:
            with os.fdopen(os.open(data / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(b"Samwise Companion data directory\ncreated_or_validated_by=v0.1.2\n")
    entries = {p.name: p.read_bytes() for p in data.iterdir()}
    mode = data.stat().st_mode
    p = call(box, "install")
    refused(p, "invalid or misplaced data ownership marker" if kind == "legacy-marker"
            else "unmarked data directory")
    assert not (root / "venv").exists()
    assert entries == {p.name: p.read_bytes() for p in data.iterdir()}
    assert data.stat().st_mode == mode


def test_db_name_and_exact_confirmation_do_not_authorize_purge(box):
    _, env = box
    data = Path(env["SAMWISE_DATA_DIR"])
    data.mkdir(mode=0o700)
    (data / "samwise.db").write_bytes(b"foreign db")
    env["SAMWISE_CONFIRM_PURGE"] = str(data)
    refused(call(box, "uninstall", "--purge-data"), "unmarked data directory")
    assert (data / "samwise.db").read_bytes() == b"foreign db"


@pytest.mark.parametrize("op", ["install", "uninstall"])
def test_unmanaged_venv_is_not_adopted_or_removed(box, op):
    root, env = box
    (root / "venv").mkdir()
    marker = root / "venv" / "keep"
    marker.write_bytes(b"other tools")
    refused(call(box, op), "refusing unmanaged virtual environment")
    assert marker.read_bytes() == b"other tools"
    assert not Path(env["SAMWISE_DATA_DIR"]).exists()


def test_confirmation_and_unknown_files_precede_any_removal(box):
    root, env = box
    data = ensure_data_dir(Settings(data_dir=Path(env["SAMWISE_DATA_DIR"])))
    secret = data / "samwise.db"
    secret.write_bytes(b"user data")
    (data / "unknown").write_text("mine")
    env["SAMWISE_CONFIRM_PURGE"] = str(data)
    refused(call(box, "uninstall", "--purge-data"), "unexpected data entry")
    (data / "unknown").unlink()
    env["SAMWISE_CONFIRM_PURGE"] = "wrong"
    refused(call(box, "uninstall", "--purge-data"), "purge confirmation did not match")
    assert secret.read_bytes() == b"user data"
    assert (data / DATA_DIR_MARKER).is_file()
    ok(call(box, "uninstall"))
    assert data.is_dir() and not (root / "venv").exists()


@pytest.mark.parametrize("location", ["home", "release", "ancestor", "inside-release"])
def test_protected_locations_refused_without_touching_them(box, location):
    root, env = box
    path = dict(home=Path(env["HOME"]), release=root, ancestor=root.parent,
                **{"inside-release": root / "not-data"})[location]
    env.update(SAMWISE_DATA_DIR=str(path), SAMWISE_CONFIRM_PURGE=str(path))
    refused(call(box, "uninstall", "--purge-data"), "refusing home, system temp root, or overlapping release/data path")
    assert not (root / "venv").exists()
    assert root.is_dir()


def test_ancestor_symlink_or_junction_refused(box):
    root, env = box
    source = Path(env["HOME"]) / "outside"
    source.mkdir()
    link = source.parent / "alias"
    if WIN:
        # A local test junction does not require developer mode or elevation.
        p = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(source)],
                           capture_output=True)
        if p.returncode:
            pytest.skip("filesystem does not permit a disposable junction")
    else:
        link.symlink_to(source, target_is_directory=True)
    try:
        env["SAMWISE_DATA_DIR"] = str(link / "new")
        refused(call(box, "install"), "refusing linked or reparse path")
        assert not (root / "venv").exists() and list(source.iterdir()) == []
    finally:
        link.rmdir() if WIN else link.unlink()


def test_missing_offline_wheelhouse_has_no_side_effects(box):
    root, env = box
    refused(call(box, "install", "--wheelhouse", str(root.parent / "absent")),
            "offline wheelhouse absent or contains no wheels")
    assert not (root / "venv").exists() and not Path(env["SAMWISE_DATA_DIR"]).exists()


def test_incomplete_offline_install_cleans_new_venv_but_keeps_initialized_data(box):
    root, env = box
    wh = root.parent / "incomplete"
    wh.mkdir()
    (wh / "unrelated-1-py3-none-any.whl").touch()
    p = call(box, "install", "--wheelhouse", str(wh))
    refused(p, "Command ")
    assert "No matching distribution" in p.stderr
    assert not (root / "venv").exists()
    assert (Path(env["SAMWISE_DATA_DIR"]) / DATA_DIR_MARKER).is_file()


def test_hardlinked_data_entry_and_copied_marker_do_not_authorize_purge(box):
    _, env = box
    data = ensure_data_dir(Settings(data_dir=Path(env["SAMWISE_DATA_DIR"])))
    elsewhere = data.parent / "not-ours"
    elsewhere.mkdir(mode=0o700)
    foreign = elsewhere / "keep"
    foreign.write_bytes(b"precious")
    os.link(foreign, data / "samwise.db")
    env["SAMWISE_CONFIRM_PURGE"] = str(data)
    refused(call(box, "uninstall", "--purge-data"), "refusing linked or non-regular file")
    assert foreign.read_bytes() == b"precious" and (data / "samwise.db").is_file()
    shutil.copy(data / DATA_DIR_MARKER, elsewhere / DATA_DIR_MARKER)  # retain private POSIX mode
    env.update(SAMWISE_DATA_DIR=str(elsewhere), SAMWISE_CONFIRM_PURGE=str(elsewhere))
    refused(call(box, "uninstall", "--purge-data"), "invalid or misplaced data ownership marker")
    assert foreign.read_bytes() == b"precious"


def test_unit_renderer_literal_paths_and_nonrecursive_substitution():
    module = tool()
    unit = module.render_unit("/opt/r %&__DATA_DIR__", "/home/u/d %&__APP_DIR__")
    assert 'ExecStart="/opt/r %%&__DATA_DIR__/venv/bin/python" -E -s -B -m samwise_companion' in unit
    assert 'Environment="SAMWISE_DATA_DIR=/home/u/d %%&__APP_DIR__"' in unit
    assert "WorkingDirectory=/opt/r %%&__DATA_DIR__\n" in unit
    assert "[Install]" not in unit


@pytest.mark.parametrize("unsafe", ['quo"te', r"back\slash", "carriage\rreturn", "line\nbreak",
                                    "tab\tkey", "$HOME", "trailing ", "../unsafe"])
def test_unit_renderer_refuses_unrepresentable_paths_in_either_field(unsafe):
    module = tool()
    with pytest.raises(module.Refused, match="unit paths must be absolute POSIX paths"):
        module.render_unit("/opt/" + unsafe, "/home/user/data")
    with pytest.raises(module.Refused, match="unit paths must be absolute POSIX paths"):
        module.render_unit("/opt/app", "/home/" + unsafe)


@pytest.mark.skipif(WIN or not shutil.which("systemd-analyze"), reason="native Linux systemd-analyze unavailable")
def test_native_unit_syntax_without_installing_a_service(tmp_path):
    root = tmp_path / "release %& spaces"
    bin_dir = root / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "python").symlink_to(sys.executable)
    unit = tmp_path / "samwise-companion.service"
    unit.write_text(tool().render_unit(str(root), str(tmp_path / "data %&")), encoding="utf-8")
    ok(subprocess.run(["systemd-analyze", "--man=no", "--generators=no", "verify", str(unit)],
                      capture_output=True, text=True, timeout=30))


def test_offline_lifecycle_import_reinstall_launch_rollback_remove(box):
    root, env = box
    wh = wheels()
    legacy = os.environ.get("SAMWISE_TEST_LEGACY_RELEASE")
    fixture_source = Path(legacy).resolve() if legacy else ROOT
    old = root.parent / "old-data"
    old.mkdir()
    db = old / "samwise.db"
    # With the optional original tree, use its database implementation (not its
    # unsafe launch/install paths). Otherwise this is explicitly a schema-2 fixture.
    code = ("from samwise_companion.db import Database; import sys; "
            "d=Database(sys.argv[1]); d.set_meta('deployment_probe','unchanged'); d.close()")
    ok(subprocess.run([sys.executable, "-E", "-s", "-B", "-c", code, str(db)],
                      cwd=fixture_source, env=env, capture_output=True, text=True, timeout=30))
    original = hashlib.sha256(db.read_bytes()).digest()
    p = call(box, "install", "--wheelhouse", wh)
    ok(p)
    assert __version__ in p.stdout
    receipt = root / "venv" / ".samwise-install.json"
    created = receipt.stat().st_mtime_ns
    importer = [sys.executable, "-I", "-B", str(root / "packaging" / "deploy.py"), "import-backup", str(db)]
    for _ in range(2):
        ok(call(box, "install", "--wheelhouse", wh))
        ok(subprocess.run(importer, cwd=env["HOME"], env=env, capture_output=True, text=True, timeout=30))
    assert receipt.stat().st_mtime_ns == created
    assert hashlib.sha256(db.read_bytes()).digest() == original
    # Dedicated console on Windows so a group interrupt cannot hit the test runner.
    p = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "tests" / "_install_foreground.py"),
                        str(root), __version__], cwd=env["HOME"], env=env, capture_output=True,
                       text=True, timeout=90, creationflags=subprocess.CREATE_NEW_CONSOLE if WIN else 0)
    ok(p)
    data = Path(env["SAMWISE_DATA_DIR"])
    with sqlite3.connect(data.as_uri() + "/samwise.db?mode=ro", uri=True) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='deployment_probe'").fetchone() == ("unchanged",)
    conn.close()
    # Refusals must leave installed runtime and all data intact.
    env["SAMWISE_CONFIRM_PURGE"] = "wrong"
    refused(call(box, "uninstall", "--purge-data"), "purge confirmation did not match")
    assert receipt.exists() and (data / "samwise.db").exists()
    for _ in range(2):
        ok(call(box, "uninstall"))
    assert not receipt.parent.exists() and (data / "samwise.db").exists()
    # Rollback reselects the untouched old snapshot and code. No down-migration.
    verify = ("from samwise_companion.db import Database; import sys; d=Database(sys.argv[1]); "
              "assert d.get_meta('deployment_probe') == 'unchanged'; d.close()")
    assert hashlib.sha256(db.read_bytes()).digest() == original
    for _ in range(2):
        ok(subprocess.run([sys.executable, "-E", "-s", "-B", "-c", verify, str(db)],
                          cwd=fixture_source, env=env, capture_output=True, text=True, timeout=30))
    env["SAMWISE_CONFIRM_PURGE"] = str(data)
    for _ in range(2):
        ok(call(box, "uninstall", "--purge-data"))
    assert not data.exists() and db.is_file()
    print("Schema-2 source:", "supplied legacy release" if legacy else "current compatible fixture",
          "| offline install, two reinstalls/imports, live health and console shutdown,",
          "two legacy database reopenings, repeat preserve/purge verified.")
