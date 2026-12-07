# Phase 10: release engineering

Phase 10 turns the authorized red-teaming platform built in phases 1 to
9 into a public beta candidate. Everything here was implemented and
observed in this environment; no commit, test result, or benchmark was
fabricated.

## Scope and plan

The phase was executed in workstreams, each with a real verification
run before commit:

1. Distribution cleanup and branding (FR-10.01, FR-10.02)
2. Reproducible build with provenance (FR-10.03)
3. Supply-chain review (FR-10.06)
4. Continuous integration (FR-10.04)
5. Release documentation (FR-10.05)
6. Beta validation and regression scorecard (FR-10.07, FR-10.08)
7. Release process (FR-10.09)

Each workstream ended with its relevant tests plus the full suite; the
final gate is below.

## Traceability

| Requirement | Implementation | Evidence | Status |
|---|---|---|---|
| FR-10.01 distribution cleanup | `MANIFEST.in`, `pyproject.toml` package-data + exclude rules; removed caches, inherited art, dev artifacts, release-please duplicates | `TestReleasePackageHygiene` (5 tests) on a real build | passed |
| FR-10.02 branding and packaging | README rewritten Mendicant-first; entrypoint `mendicant`; inherited Mitsu attribution kept | `test_console_entrypoint_and_metadata`, README attribution section | passed |
| FR-10.03 reproducible build | `scripts/release/build.py`: git-archive checkout, `--no-isolation` build, `SHA256SUMS.txt`, `provenance.json` (commit, tag, dirty flag, uv.lock sha256, artifacts) | observed end-to-end run; wheel 405720 bytes at commit af05dcb, rebuilt at 3ddcd1d | passed |
| FR-10.04 continuous integration | `.github/workflows/ci.yml`: matrix py3.11/3.12, supply-chain gate, junit parse that fails on any skip; `scripts/ci_local.sh` mirrors it | observed `336 passed, no skipped tests, all gates passed` | passed |
| FR-10.05 release documentation | setup, configuration, troubleshooting, backup, data-handling, authorization, known-limitations, releasing, changelog | files exist, committed, sdist carries operator docs | passed |
| FR-10.06 supply-chain review | `scripts/supply_chain_inventory.py` (PEP 508 marker closure), 55-distribution inventory, license flags, allowlist gate | `TestSupplyChainReview` (5 tests); residual risk documented in `supply-chain.md` (svglib LGPL accepted for beta) | passed |
| FR-10.07 beta validation | `scripts/validate_beta.py`: build, isolated `--target` install, import + admin CLI smoke, independent re-runs of phase 7.1/7.2/7.3 and phase 8 suites | observed: 18 + 19 + 8 + 22 passed, 0 failed, 0 skipped; see `beta-validation.md` | passed |
| FR-10.08 regression scorecard | `scripts/regression_scorecard.py`: five groups run via real pytest subprocesses, junit-tallied, generated `scorecard.md` | observed: report accuracy 7, false verification resistance 10, policy rejection 19, diagnostic accuracy 6, lifecycle integrity 8, all zero skip | passed |
| FR-10.09 release process | `scripts/release/release.py` gates: version required, clean tree, untagged HEAD, beta validation green, changelog present, `MENDICANT_RELEASE_APPROVED=1`; `releasing.md`, `changelog.md` with migration notes and rollback | `TestReleaseProcessGate` (5 tests); no auto-publish workflow remains | passed |

## Observed final gate

```
$ sh scripts/ci_local.sh
336 passed, 14 warnings in 125.47s
== skipped is not passed ==
no skipped tests
ci_local: all gates passed
```

Beta validation (`python3 scripts/validate_beta.py`): PASS, output
recorded in `beta-validation.md`.

Scorecard (`python3 scripts/regression_scorecard.py --write`): all
five groups pass with zero skips; `scorecard.md` embeds the observed
counts and methodology.

## Changelog

Phase 10 commits, oldest first:

- `af05dcb` distribution cleanup, branding, supply-chain inventory,
  reproducible build, phase 10 hygiene and supply-chain tests
- `ebd5c07` CI workflow, release workflow with environment gate,
  local CI runner
- docs workstream: setup, configuration, troubleshooting, backup,
  data-handling, authorization, known-limitations
- `7c0d76c` regression scorecard generator and generated scorecard
- `9719cc1` beta validation runner
- `3ddcd1d` release process gate, changelog, releasing docs, gate
  tests

## Reproduction commands

From a checkout at the branch tip (`git log --oneline`):

```sh
# full gate (unit + integration + PTY + security), zero skips required
sh scripts/ci_local.sh

# supply-chain review alone
python3 scripts/supply_chain_inventory.py
python3 scripts/supply_chain_inventory.py --allowlist docs/mendicant/supply-chain-allowlist.json

# reproducible build
python3 scripts/release/build.py

# beta validation (build + clean install + acceptance suites)
python3 scripts/validate_beta.py

# regression scorecard (regenerates docs/mendicant/scorecard.md)
python3 scripts/regression_scorecard.py --write

# release gate (aborts without maintainer approval; never publishes)
MENDICANT_RELEASE_APPROVED=1 RELEASE_VERSION=v0.1.0 \
    python3 scripts/release/release.py
```

## Known limitations

Disclosed in `known-limitations.md`; the load-bearing ones:

- Validated platform matrix is narrower than the documented one:
  Linux/Python 3.12 was exercised here; macOS and Python 3.10 to 3.11
  rest on the CI matrix, not on an observed run in this environment.
- svglib (LGPL-3.0-or-later via xhtml2pdf) is accepted for beta with
  a replacement follow-up; the review is otherwise clean of copyleft.
- Governance trust labels are recorded and diffable but not enforced
  at runtime.
- PTY goldens assume frozen repaint timers
  (MENDICANT_PTY_NO_TICKS=1); under real-time repaints, goldens are
  regenerated with MENDICANT_REGEN_GOLDEN=1.

## Exit assessment

Against the phase exit criteria: no known unresolved release-blocking
authorization, evidence-integrity, or engagement-isolation defects
exist at this commit. Known limitations and the platform-coverage gap
are disclosed above and in `known-limitations.md`. No test was
skipped in the final gate. Passing these finite fixture gates does
not establish production readiness or universal security, and no
live assessment activity was executed as part of validation.
