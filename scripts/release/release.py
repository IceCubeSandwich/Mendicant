#!/usr/bin/env python3
"""Gated release process (FR-10.09).

Tag the reviewed source, generate the changelog from git history,
and assemble the release bundle (wheel + sdist + checksums +
provenance). Publication is gated on explicit maintainer approval
and a green beta validation; without approval the script aborts
before anything is tagged or written.

Usage:
  MENDICANT_RELEASE_APPROVED=1 RELEASE_VERSION=v0.1.0-beta.1 \
      python3 scripts/release/release.py

The gate is intentionally an explicit environment variable, not a
prompt default: accidental publication must be harder than typing
"y".
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True
    )
    if check and proc.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def main() -> int:
    version = os.environ.get("RELEASE_VERSION")
    if not version:
        raise SystemExit(
            "RELEASE_VERSION is required, e.g. RELEASE_VERSION=v0.1.0-beta.1"
        )

    approved = os.environ.get("MENDICANT_RELEASE_APPROVED") == "1"
    print(f"release {version}")

    dirty = bool(_git("status", "--porcelain"))
    if dirty:
        print("refusing: working tree has uncommitted changes")
        return 1

    head = _git("rev-parse", "HEAD")
    tag = _git("tag", "--points-at", "HEAD", check=False)
    if tag:
        print(f"refusing: HEAD already carries tag {tag}")
        return 1

    print("== gate 1: beta validation ==")
    val = subprocess.run(
        [sys.executable, "scripts/validate_beta.py"], cwd=REPO_ROOT
    )
    if val.returncode != 0:
        print("refusing: beta validation did not pass")
        return 1

    print("== gate 2: maintainer approval ==")
    if not approved:
        print(
            "refusing: publication requires explicit maintainer approval.\n"
            "Re-run with MENDICANT_RELEASE_APPROVED=1 after review."
        )
        return 1

    changelog = (
        REPO_ROOT / "docs" / "mendicant" / "changelog.md"
    )
    if not changelog.exists():
        print("refusing: docs/mendicant/changelog.md is missing")
        return 1

    _git("tag", "-a", version, "-m", f"Mendicant {version} public beta")
    print(f"tagged {version} at {head[:12]}")

    print("== gate 3: build from the tagged tree ==")
    build = subprocess.run(
        [sys.executable, "scripts/release/build.py"], cwd=REPO_ROOT
    )
    if build.returncode != 0:
        return 1

    print(
        "\nrelease bundle ready in dist/ (wheel, sdist, SHA256SUMS.txt, "
        "provenance.json)\n"
        f"tagged at {datetime.now(timezone.utc).isoformat()}\n"
        "Attaching changelog and provenance to the release notes is a "
        "manual step; nothing is auto-published."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
