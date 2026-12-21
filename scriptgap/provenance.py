"""What a run was given, recorded so the pre-registration claim can be checked.

The README promises that the items, RUBRIC.md and ANALYSIS_PLAN.md are frozen
under the git tag `prereg` before any model is called. This module compares
the files as they are now with their versions at that tag, so the runner can
refuse to call a model on an unfrozen dataset and every run carries a manifest
saying exactly what it was given.
"""
from __future__ import annotations

import hashlib
import platform
import subprocess
from importlib import metadata
from pathlib import Path

from .common import ROOT

PREREG_TAG = "prereg"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def _git(*args: str) -> bytes | None:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                             check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout


def _git_str(*args: str) -> str | None:
    out = _git(*args)
    return out.decode().strip() if out is not None else None


def freeze_status(files: dict[str, Path]) -> dict:
    """`files` maps each file's path in the repository (as stored at the tag)
    to where it is read from now. For each file: its sha256 now, and whether
    it is byte-identical to its version at the `prereg` tag (None when there
    is no tag, or the file is not in it)."""
    tag_commit = _git_str("rev-parse", "--verify", "--quiet", f"refs/tags/{PREREG_TAG}^{{commit}}")
    status = {
        "git_commit": _git_str("rev-parse", "HEAD"),
        "prereg_tag": PREREG_TAG,
        "prereg_commit": tag_commit or None,
        "files": {},
    }
    for rel, path in files.items():
        now = path.read_bytes() if path.exists() else b""
        entry = {"sha256": sha256_bytes(now), "matches_prereg": None}
        if tag_commit:
            frozen = _git("show", f"{tag_commit}:{rel}")
            if frozen is not None:
                entry["matches_prereg"] = frozen == now
        status["files"][rel] = entry
    return status


def environment() -> dict:
    def version(pkg: str) -> str | None:
        try:
            return metadata.version(pkg)
        except metadata.PackageNotFoundError:
            return None

    return {"python": platform.python_version(),
            "packages": {p: version(p) for p in ("anthropic", "openai", "requests")}}
