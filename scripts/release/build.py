#!/usr/bin/env python3
"""Reproducible release build (FR-10.03).

Builds the sdist and wheel from a *clean checkout*: the source tree is
materialized with ``git archive`` (committed files only, no untracked or
ignored files), so the artifacts never depend on the local working
directory. Dependency versions are documented from uv.lock at build time.

Outputs into ./dist/:
  mendicant-<version>.tar.gz      sdist
  mendicant-<version>-py3-none-any.whl
  SHA256SUMS.txt                  checksums of the above
  provenance.json                 build provenance record

Nothing is published; upload stays a manual maintainer step (FR-10.09).
"""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DIST_DIR = REPO_ROOT / "dist"


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    commit = _git("rev-parse", "HEAD")
    dirty = bool(_git("status", "--porcelain"))
    describe = subprocess.run(
        ["git", "describe", "--tags", "--exact-match"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    tag = describe.stdout.strip() if describe.returncode == 0 else None
    if dirty:
        print(
            "warning: working tree has uncommitted changes; the build uses "
            "git archive of HEAD, so they are excluded from the artifacts.",
            file=sys.stderr,
        )

    lock_path = REPO_ROOT / "uv.lock"
    lock_hash = _sha256(lock_path) if lock_path.exists() else None
    if lock_path.exists():
        print(f"dependency lock: uv.lock sha256={lock_hash}")

    DIST_DIR.mkdir(exist_ok=True)
    started = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix="mendicant-build-") as tmp:
        archive = Path(tmp) / "src.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            stdout=archive.open("wb"),
        )
        source_dir = Path(tmp) / "checkout"
        source_dir.mkdir()
        subprocess.run(
            ["tar", "-xf", str(archive), "-C", str(source_dir)],
            check=True,
        )

        subprocess.run(
            [
                sys.executable,
                "-m",
                "build",
                "--no-isolation",
                "--outdir",
                str(DIST_DIR),
                ".",
            ],
            # setuptools resolves relative paths (package-dir ".", data
            # files) against the process cwd: build inside the tree.
            cwd=source_dir,
            check=True,
        )

    artifacts = sorted(
        p for p in DIST_DIR.iterdir() if p.suffix in {".gz", ".whl"} and p.is_file()
    )
    if len(artifacts) < 2:
        print("error: expected sdist and wheel in dist/", file=sys.stderr)
        return 1

    checksums = "\n".join(f"{_sha256(p)}  {p.name}" for p in artifacts) + "\n"
    (DIST_DIR / "SHA256SUMS.txt").write_text(checksums, encoding="utf-8")

    provenance = {
        "package": "mendicant",
        "source": "git-archive(HEAD)",
        "git_commit": commit,
        "git_tag": tag,
        "tree_dirty_at_build": dirty,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "builder": "scripts/release/build.py",
        "built_at_utc": datetime.now(timezone.utc).isoformat(),
        "started_at_utc": started.isoformat(),
        "dependency_lock": {"file": "uv.lock", "sha256": lock_hash},
        "artifacts": [
            {"name": p.name, "sha256": _sha256(p), "bytes": p.stat().st_size}
            for p in artifacts
        ],
    }
    (DIST_DIR / "provenance.json").write_text(
        json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {len(artifacts)} artifacts, SHA256SUMS.txt, provenance.json -> {DIST_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
