#!/usr/bin/env python3
"""Dependency inventory and license review support (FR-10.06).

Walks the dependency closure of the mendicant package (pyproject
requirements expanded through installed ``Requires-Dist`` metadata) and
reports, per distribution: installed version, license (SPDX expression
when the metadata provides one), and a copyleft/risk flag.

The closure is computed from installed metadata rather than uv.lock so
the review reflects what actually ships in an environment; uv.lock stays
the pinned build reference (its hash is recorded in release provenance).

Outputs JSON by default; ``--markdown`` emits the review table used in
docs/mendicant/supply-chain.md.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from importlib import metadata as importlib_metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: License families that need human review before we can claim clean-room
#: compliance. MIT/BSD/Apache/Python-software/ISC/Unlicense/CC0-style
#: permissive terms are accepted with attribution preserved in LICENSE.
#: "see license.txt"-style references (e.g. ReportLab's BSD text) are
#: permissive, not a review trigger.
COPYLEFT_RE = re.compile(r"\b(agpl|affero|gpl|lgpl|sspl|proprietary)\b", re.I)

_BSD3_HINT = re.compile(r"3\.\s+Neither the name", re.S)


def _normalize_license(license_text: str) -> str:
    """Collapse full license texts to a short label for the review table;
    the full text stays in the installed dist metadata."""
    if len(license_text) > 80:
        if _BSD3_HINT.search(license_text):
            return "BSD-3-Clause (full text in dist metadata)"
        return license_text.splitlines()[0].strip()[:80] + " ..."
    return license_text


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pyproject_requirements() -> list[str]:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    deps = list(data.get("project", {}).get("dependencies") or [])
    for extra_deps in (data.get("project", {}).get("optional-dependencies") or {}).values():
        deps.extend(extra_deps)
    return deps


def _parse_requirement(spec: str):
    from packaging.requirements import InvalidRequirement, Requirement

    try:
        return Requirement(spec)
    except InvalidRequirement:
        return None


def _requirement_name(spec: str) -> str:
    # "Pillow>=10.0.0" -> "pillow"; extras like "SQLAlchemy[asyncio]" lose
    # the extra for closure walking.
    match = re.match(r"([A-Za-z0-9_.-]+)", spec.strip())
    return _normalize(match.group(1)) if match else ""


def _marker_selected(marker, extras: frozenset[str]) -> bool:
    """Evaluate a PEP 508 marker with the current environment and the
    extras the parent requirement was requested with. Markers that only
    reference ``extra`` are checked against each requested extra; markers
    referencing platform/python facts use the real environment."""
    from packaging.markers import default_environment

    if marker is None:
        return True
    env = default_environment()
    uses_extra = re.search(r"\bextra\b", str(marker)) is not None
    if not uses_extra:
        return marker.evaluate(env)
    return any(marker.evaluate({**env, "extra": e}) for e in ({"", *extras}))


def dependency_closure() -> dict[str, dict]:
    """Name -> {version, license, requires} for every installed distribution
    reachable from pyproject dependencies with default markers honored.
    Optional extras (like the litellm extra) are still walked for license
    visibility but their dependencies do not expand unless selected.
    Missing installs are reported with version None so gaps are visible,
    never silent."""
    closure: dict[str, dict] = {}
    queue: list[tuple[str, frozenset[str]]] = []
    for spec in _pyproject_requirements():
        req = _parse_requirement(spec)
        if req is not None:
            queue.append((_normalize(req.name), frozenset(req.extras)))
    while queue:
        name, extras = queue.pop()
        if name in closure:
            continue
        try:
            dist = importlib_metadata.distribution(name)
        except importlib_metadata.PackageNotFoundError:
            closure[name] = {"version": None, "license": "not installed", "requires": []}
            continue
        meta = dist.metadata
        license_text = (meta.get("License-Expression") or "").strip()
        if not license_text:
            license_text = (meta.get("License") or "").strip()
        if not license_text:
            license_text = "; ".join(
                c.split("::", 1)[1].strip()
                for c in (meta.get_all("Classifier") or [])
                if c.startswith("License ::")
            )
        requires: list[str] = []
        for req_str in dist.requires or []:
            req = _parse_requirement(req_str)
            if req is None:
                continue
            if not _marker_selected(req.marker, extras):
                continue
            child = _normalize(req.name)
            requires.append(child)
            queue.append((child, frozenset(req.extras)))
        closure[name] = {
            "version": dist.version,
            "license": license_text or "unknown",
            "requires": sorted(set(requires)),
        }
    return closure


def risk_flags(license_text: str) -> list[str]:
    if not license_text:
        return ["unknown"]
    return ["copyleft review"] if COPYLEFT_RE.search(license_text) else []


def build_report() -> dict:
    closure = dependency_closure()
    rows = []
    optional_missing = []
    for name in sorted(closure):
        info = closure[name]
        if info["version"] is None:
            # Optional extra (e.g. the litellm provider) not installed in
            # this environment: informational, not a review gate.
            optional_missing.append(name)
            continue
        license_text = _normalize_license(info["license"])
        rows.append(
            {
                "name": name,
                "version": info["version"],
                "license": license_text,
                "flags": risk_flags(license_text),
            }
        )
    return {
        "package": "mendicant",
        "requirements_source": "pyproject.toml",
        "distributions": rows,
        "optional_not_installed": optional_missing,
        "flagged": [r["name"] for r in rows if r["flags"]],
    }


def render_markdown(report: dict) -> str:
    lines = [
        "| Distribution | Version | License | Review flags |",
        "|---|---|---|---|",
    ]
    for row in report["distributions"]:
        version = row["version"] or "not installed"
        flags = ", ".join(row["flags"]) or "-"
        lines.append(f"| {row['name']} | {version} | {row['license']} | {flags} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--markdown", action="store_true", help="emit markdown table")
    parser.add_argument("--out", type=Path, default=None, help="write to a file")
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=None,
        help=(
            "JSON list of distribution names whose copyleft flag has been "
            "reviewed and documented as residual risk (FR-10.06). Unflagged "
            "names are rejected so the list cannot drift."
        ),
    )
    args = parser.parse_args(argv)

    report = build_report()
    allowlisted: list[str] = []
    if args.allowlist and args.allowlist.exists():
        allowlisted = json.loads(args.allowlist.read_text())
        unknown = sorted(set(allowlisted) - set(report["flagged"]))
        if unknown:
            print(
                f"error: allowlist names not currently flagged (stale review): {unknown}",
                file=sys.stderr,
            )
            return 2
        report["reviewed_residual_risk"] = allowlisted
    text = render_markdown(report) if args.markdown else json.dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(text, end="")
    # FR-10.06: exit non-zero when anything needs human review, so CI can
    # gate on it. This is a gate signal, not a compliance claim.
    return 1 if [f for f in report["flagged"] if f not in allowlisted] else 0


if __name__ == "__main__":
    raise SystemExit(main())
