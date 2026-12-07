#!/bin/sh
# Local CI runner (FR-10.04): mirrors .github/workflows/ci.yml so the
# exact CI sequence is reproducible on a workstation.
#
#   sh scripts/ci_local.sh
#
# Fails on test failures and on any skipped test ("skipped is not passed").
set -eu

cd "$(dirname "$0")/.."

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/mendicant-xdg-runtime}"
mkdir -p "$XDG_RUNTIME_DIR"

echo "== supply-chain license gate =="
python3 scripts/supply_chain_inventory.py \
  --allowlist docs/mendicant/supply-chain-allowlist.json > /dev/null

echo "== full test suite =="
JUNIT="$(mktemp -t mendicant-junit.XXXXXX.xml)"
python3 -m pytest tests/ -q -ra --junitxml="$JUNIT"

echo "== skipped is not passed =="
python3 - "$JUNIT" <<'PY'
import sys
import xml.etree.ElementTree as ET

tree = ET.parse(sys.argv[1])
skipped = [
    f"{tc.get('classname')}::{tc.get('name')}: "
    + (tc.findtext("skipped") or "no reason")
    for ts in tree.iter("testsuite")
    for tc in ts.iter("testcase")
    if tc.find("skipped") is not None
]
if skipped:
    print(f"{len(skipped)} test(s) skipped; skipped is not passed:")
    print("\n".join(skipped))
    sys.exit(1)
print("no skipped tests")
PY

echo "ci_local: all gates passed"
