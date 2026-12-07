#!/usr/bin/env python3
"""Fixture-based regression scorecard (FR-10.08).

Runs the acceptance groups with real pytest subprocesses against the
fixture suite, counts passed/failed/skipped from junit XML, and writes
docs/mendicant/scorecard.md with the observed numbers and the
methodology. Every number in the document comes from an actual run;
nothing is hand-edited.

Groups map to the cross-phase acceptance scorecard:

- report accuracy: verified claims reconcile with fixture ground truth
- false verification resistance: negative paths cannot fabricate
  verified claims
- policy rejection correctness: out-of-scope and unauthorized fixture
  actions are refused
- diagnostic accuracy: unknowns stay unknown, bundles stay redacted
- lifecycle integrity: no automatic replay, consistency under failure,
  retention and removal

Usage:
  python3 scripts/regression_scorecard.py              # run and print
  python3 scripts/regression_scorecard.py --write    # also write the doc
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

GROUPS: list[dict] = [
    {
        "id": "report-accuracy",
        "title": "Fixture report accuracy",
        "method": (
            "Verification decisions are compared against fixture ground "
            "truth: reports must reconcile evidence references, attribute "
            "provenance, and never present unsuccessful work as complete."
        ),
        "args": [
            "tests/test_phase7_1.py",
            "-k",
            "report or reconciliation or verified or attribution",
        ],
    },
    {
        "id": "false-verification",
        "title": "False verification resistance",
        "method": (
            "Negative paths try to fabricate verified claims: findings "
            "can never self-mark verified, verification refuses empty, "
            "unknown, cross-engagement or drifted evidence, and retraction "
            "preserves lineage. Target count of accepted false "
            "verifications: zero."
        ),
        "args": [
            "tests/test_phase7_1.py",
            "-k",
            "never or refuses or rejects or candidate or retraction",
        ],
    },
    {
        "id": "policy-rejection",
        "title": "Policy rejection correctness",
        "method": (
            "The authorization boundary suite drives out-of-scope and "
            "uncredited fixture actions; every one must be refused and "
            "audited. Target permitted unauthorized actions: zero."
        ),
        "args": ["tests/test_phase7_2.py"],
    },
    {
        "id": "diagnostic-accuracy",
        "title": "Diagnostic accuracy",
        "method": (
            "Diagnostics must distinguish database/application/MCP "
            "health, keep unknown fields unknown (never zero), report "
            "metric freshness, and export bundles that pass secret-scan "
            "tests with planted canaries."
        ),
        "args": [
            "tests/test_phase8.py",
            "-k",
            "diagnostic or redact or health or unknown or stale",
        ],
    },
    {
        "id": "lifecycle-integrity",
        "title": "Lifecycle integrity",
        "method": (
            "Interrupted work is surfaced for review and never replayed "
            "automatically; injected transaction failures leave no "
            "partially committed records; retention, export and removal "
            "procedures do not expose unrelated engagements."
        ),
        "args": ["tests/test_phase7_3.py"],
    },
]


def _run_group(group: dict, env: dict) -> dict:
    with tempfile.TemporaryDirectory(prefix="scorecard-") as tmp:
        junit = Path(tmp) / "junit.xml"
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", *group["args"], "-q", "--junitxml", str(junit)],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=900,
        )
        tree = ET.parse(junit)
        counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
        for ts in tree.iter("testsuite"):
            counts["passed"] += int(ts.get("tests", 0)) - (
                int(ts.get("failures", 0))
                + int(ts.get("errors", 0))
                + int(ts.get("skipped", 0))
            )
            counts["failed"] += int(ts.get("failures", 0))
            counts["errors"] += int(ts.get("errors", 0))
            counts["skipped"] += int(ts.get("skipped", 0))
        return {
            **group,
            "counts": counts,
            "pytest_rc": proc.returncode,
            "ok": proc.returncode == 0 and counts["skipped"] == 0 and counts["errors"] == 0,
        }


def render_markdown(results: list[dict], commit: str) -> str:
    lines = [
        "# Regression scorecard (FR-10.08)",
        "",
        "Fixture-based acceptance results with methodology. All fixtures "
        "are synthetic (inert tool names, loopback-scope targets, planted "
        "canary secrets as detection controls); no live assessment "
        "activity runs as part of validation. These are finite test-suite "
        "gates, not promises of zero real-world defects.",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()} against commit `{commit}` by `scripts/regression_scorecard.py` (observed results, not targets).",
        "",
        "| Group | Passed | Failed | Errors | Skipped | Verdict |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        c = r["counts"]
        verdict = "pass" if r["ok"] else "FAIL"
        lines.append(
            f"| {r['title']} | {c['passed']} | {c['failed']} | {c['errors']} | {c['skipped']} | {verdict} |"
        )
    lines.append("")
    lines.append("## Methodology per group")
    lines.append("")
    for r in results:
        lines.append(f"### {r['title']}")
        lines.append("")
        lines.append(r["method"])
        lines.append("")
        lines.append(f"Command: `python3 -m pytest {' '.join(r['args'])} -q`")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write docs/mendicant/scorecard.md")
    args = parser.parse_args(argv)

    import os

    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/tmp/mendicant-xdg-runtime")

    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    results = [_run_group(group, env) for group in GROUPS]
    for r in results:
        c = r["counts"]
        status = "ok" if r["ok"] else "NOT OK"
        print(
            f"{r['id']:24s} passed={c['passed']:3d} failed={c['failed']} "
            f"errors={c['errors']} skipped={c['skipped']}  {status}"
        )

    markdown = render_markdown(results, commit)
    if args.write:
        out = REPO_ROOT / "docs" / "mendicant" / "scorecard.md"
        out.write_text(markdown + "\n", encoding="utf-8")
        print(f"wrote {out}")

    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
