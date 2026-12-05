import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from samwise_companion.version import APP_ID, __version__
from tools.verify_release import check_shell_bytes, verify


def test_sw062_manifest_must_verify_from_extraction_root(tmp_path):
    root = tmp_path / f"{APP_ID}-{__version__}"
    root.mkdir()
    file = root / "example.txt"
    file.write_bytes(b"fixture")
    (root / "MANIFEST.sha256").write_text(hashlib.sha256(file.read_bytes()).hexdigest() + "  example.txt\n")
    assert verify(root) == 1
    split = tmp_path / "incorrect-root"
    split.mkdir()
    shutil.move(root / "MANIFEST.sha256", split / "MANIFEST.sha256")
    for location, reason in ((split, b"file set mismatch"), (root, b"missing or linked MANIFEST.sha256")):
        result = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve().parents[1]
                                 / "tools/verify_release.py")], cwd=location, capture_output=True)
        assert result.returncode == 1 and reason in result.stderr


def test_manifest_rejects_modified_and_unlisted_files(tmp_path):
    (tmp_path / "file").write_bytes(b"original")
    (tmp_path / "MANIFEST.sha256").write_text(hashlib.sha256(b"original").hexdigest() + "  file\n")
    (tmp_path / "file").write_bytes(b"edited")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify(tmp_path)
    (tmp_path / "extra").write_bytes(b"")
    with pytest.raises(ValueError, match="file set mismatch"):
        verify(tmp_path)


def test_sw074_release_shell_bytes():
    root = Path(__file__).resolve().parents[1]
    names = {line.split("  ", 1)[1] for line in (root / "MANIFEST.sha256").read_text("utf-8").splitlines()}
    assert {"install.sh", "run.sh", "uninstall.sh"} <= names
    for name in sorted(names):
        check_shell_bytes(name, (root / name).read_bytes())


@pytest.mark.parametrize("name", ["nested/setup.sh", "nested/check.bash", "nested/launcher"])
def test_sw074_reject_even_correctly_checksummed_crlf_script(tmp_path, name):
    script = tmp_path / name
    script.parent.mkdir()
    data = b"#!/usr/bin/env bash\nset -euo pipefail\r\n"
    script.write_bytes(data)
    (tmp_path / "MANIFEST.sha256").write_text(hashlib.sha256(data).hexdigest() + "  " + name + "\n")
    with pytest.raises(ValueError, match="shell script requires LF line endings: " + name):
        verify(tmp_path)


def test_sw074_non_shell_binary_with_cr_is_not_misclassified():
    check_shell_bytes("samwise_companion/web/static/audio/test-tone.wav", b"RIFF\r\n\x00")
    check_shell_bytes("README.md", b"# text\r\n")
    check_shell_bytes("run.ps1", b"param()\r\n")


def test_sw074_gitattributes_assigns_platform_conventions():
    root = Path(__file__).resolve().parents[1]
    raw = (root / ".gitattributes").read_bytes()
    assert b"\r" not in raw
    rules = {}
    for line in raw.decode("ascii").splitlines():
        if line and not line.startswith("#"):
            pattern, *attrs = line.split()
            rules[pattern] = attrs
    # Without this default, Windows Git may rewrite bytes covered by the manifest.
    assert rules["*"] == ["-text"]
    for pattern in ("*.sh", "*.bash", "*.service", ".gitattributes", "MANIFEST.sha256"):
        assert rules[pattern] == ["text", "eol=lf"], pattern
    assert rules["*.ps1"] == ["text", "eol=crlf"]


def test_sw074_linux_service_is_lf_and_windows_launchers_are_crlf():
    root = Path(__file__).resolve().parents[1]
    assert b"\r" not in (root / "packaging" / "samwise-companion.service").read_bytes()
    for name in ("install.ps1", "run.ps1", "uninstall.ps1"):
        data = (root / name).read_bytes()
        assert data.count(b"\n") == data.count(b"\r\n") > 0, name
        assert data.count(b"\r") == data.count(b"\r\n"), name
