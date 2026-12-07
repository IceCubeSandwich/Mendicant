#!/usr/bin/env python3
"""Beta validation (FR-10.07).

Repeats the clean-install smoke test and independently reproduces the
security and evidence-integrity acceptance groups from a built wheel
installed into an isolated target directory. Observed results are
printed; any failure aborts with a non-zero exit.

Steps:
1. Build the wheel and sdist via scripts/release/build.py.
2. pip install the wheel into a fresh --target directory (no deps).
3. Smoke: import mitsu, run `python -m mitsu admin --help` from the
   installed copy.
4. Re-run the security and evidence-integrity acceptance subsets
   (phase 7.1/7.2/7.3, phase 8) against the checked-out tree, asserting
   zero failures and zero skips from junit XML.

Usage:
  python3 scripts/validate_beta.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

REPRODUCTION_SUITES = [
    ("evidence-integrity", ["tests/test_phase7_1.py"]),
    ("authorization-boundary", ["tests/test_phase7_2.py"]),
    ("lifecycle-integrity", ["tests/test_phase7_3.py"]),
    ("diagnostics", ["tests/test_phase8.py"]),
]


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print(f"$ {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, **kw)


def main() -> int:
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/tmp/mendicant-xdg-runtime")

    print("== 1. reproducible build ==")
    build = _run([sys.executable, "scripts/release/build.py"], env=env, timeout=900)
    if build.returncode != 0:
        print(build.stdout)
        print(build.stderr)
        print("FAIL: build")
        return 1
    dist = REPO_ROOT / "dist"
    wheel = next(dist.glob("mendicant-*.whl"))
    print(f"built {wheel.name}")

    print("== 2. clean install into isolated target ==")
    with tempfile.TemporaryDirectory(prefix="beta-smoke-") as tmp:
        target = Path(tmp) / "site"
        inst = _run(
            [sys.executable, "-m", "pip", "install", "--target", str(target),
             "--no-deps", str(wheel)],
            env=env, timeout=600,
        )
        if inst.returncode != 0:
            print(inst.stderr)
            print("FAIL: pip install --target")
            return 1

        print("== 3. smoke: import and admin CLI ==")
        smoke_env = dict(env)
        smoke_env["PYTHONPATH"] = str(target)
        imp = _run(
            [sys.executable, "-c",
             "import mitsu; from mitsu.__main__ import main; print('import ok')"],
            env=smoke_env,
        )
        if imp.returncode != 0 or "import ok" not in imp.stdout:
            print(imp.stdout, imp.stderr)
            print("FAIL: import smoke")
            return 1
        admin = _run([sys.executable, "-m", "mitsu", "admin", "--help"], env=smoke_env)
        if admin.returncode != 0 or "usage" not in admin.stdout.lower():
            print(admin.stdout, admin.stderr)
            print("FAIL: admin CLI smoke")
            return 1
        print("clean-install smoke passed")

    print("== 4. independent reproduction of acceptance suites ==")
    overall_ok = True
    for name, suites in REPRODUCTION_SUITES:
        with tempfile.TemporaryDirectory(prefix=f"beta-{name}-") as tmp:
            junit = Path(tmp) / "junit.xml"
            proc = _run(
                [sys.executable, "-m", "pytest", *suites, "-q", "--junitxml", str(junit)],
                env=env, timeout=900,
            )
            tree = ET.parse(junit)
            passed = failed = errors = skipped = 0
            for ts in tree.iter("testsuite"):
                passed += int(ts.get("tests", 0)) - (
                    int(ts.get("failures", 0)) + int(ts.get("errors", 0))
                    + int(ts.get("skipped", 0))
                )
                failed += int(ts.get("failures", 0))
                errors += int(ts.get("errors", 0))
                skipped += int(ts.get("skipped", 0))
            ok = proc.returncode == 0 and skipped == 0 and errors == 0
            overall_ok &= ok
            print(
                f"{name:24s} passed={passed:3d} failed={failed} "
                f"errors={errors} skipped={skipped}  {'ok' if ok else 'FAIL'}"
            )
            if not ok:
                print(proc.stdout[-3000:])
                print(proc.stderr[-3000:])

    print("== beta validation: " + ("PASS" if overall_ok else "FAIL") + " ==")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
