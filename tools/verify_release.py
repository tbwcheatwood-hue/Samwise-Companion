"""Verify an extracted release from its root: python -I tools/verify_release.py."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path, PurePosixPath


def check_shell_bytes(name: str, data: bytes) -> None:
    # read_text() would silently normalize the very defect we must reject.
    first = data.partition(b"\n")[0]
    shell = (PurePosixPath(name).suffix in {".sh", ".bash"}
             or re.match(rb"^#![ \t]*(?:\S*/)?(?:env[ \t]+(?:-S[ \t]+)?)?(?:bash|sh|dash|ksh|zsh)\b", first))
    if shell and b"\r" in data:
        raise ValueError(f"shell script requires LF line endings: {name}")


def verify(root: Path) -> int:
    manifest = root / "MANIFEST.sha256"
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError("missing or linked MANIFEST.sha256: run from the extracted release root")
    expected = {}
    seen = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            raise ValueError("malformed manifest line")
        digest, name = match.groups()
        p = PurePosixPath(name)
        if (p.as_posix() != name or p.is_absolute() or ".." in p.parts
                or any(c in name for c in (":", "\\", "\0"))
                or name == manifest.name or name.casefold() in seen):
            raise ValueError(f"unsafe or duplicate entry: {name!r}")
        seen.add(name.casefold())
        expected[name] = digest
    files = set()
    for path in root.rglob("*"):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"linked path: {path}")
        if path.is_file() and path != manifest:
            files.add(path.relative_to(root).as_posix())
    if not expected or files != expected.keys():
        raise ValueError(f"file set mismatch: missing={expected.keys()-files}, extra={files-expected.keys()}")
    for name, digest in expected.items():
        data = (root / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"checksum mismatch: {name}")
        check_shell_bytes(name, data)
    print(f"OK: {len(expected)} SHA-256 checks; exact file set verified from {root.name}")
    return len(expected)


if __name__ == "__main__":
    try:
        verify(Path.cwd())
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
