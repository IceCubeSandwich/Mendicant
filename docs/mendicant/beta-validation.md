# Beta validation (FR-10.07)

## Method

`python3 scripts/validate_beta.py` performs, in order:

1. A reproducible build from a clean `git archive` checkout via
   `scripts/release/build.py` (provenance recorded in `dist/provenance.json`).
2. A clean install of the built wheel into a fresh temporary
   `--target` directory with `--no-deps`.
3. A smoke test from the installed copy: `import mitsu` and
   `python3 -m mitsu admin --help` with `PYTHONPATH` pointed at the
   isolated target.
4. Independent re-runs of the security and evidence-integrity
   acceptance suites (phase 7.1, 7.2, 7.3, phase 8) with results
   tallied from junit XML. A single skip fails the run.

## Observed results

Run on Linux (x86_64), Python 3.12.12, PostgreSQL 14+ fixture via
pgserver, commit `3ddcd1d`:

- clean-install smoke: passed (import + admin CLI from the installed wheel)
- evidence integrity (phase 7.1): 18 passed, 0 failed, 0 skipped
- authorization boundary (phase 7.2): 19 passed, 0 failed, 0 skipped
- lifecycle integrity (phase 7.3): 8 passed, 0 failed, 0 skipped
- diagnostics (phase 8): 22 passed, 0 failed, 0 skipped

The full suite (336 tests at the time of the beta run) passes with
zero skips via `scripts/ci_local.sh`, which mirrors the CI workflow
gates.

## Platform coverage

The documented supported set is Linux and macOS on Python 3.10 to
3.12 with PostgreSQL 14 or later. In this validation environment only
Linux on Python 3.12 was exercised; the macOS and the Python 3.10 to
3.11 legs are covered by the CI matrix but were not observed here.
See `known-limitations.md` for the disclosed gap.

## Boundary

This validation runs fixture suites only. No live assessment
activity against third-party targets is part of automated
validation, and passing these gates does not establish production
readiness or universal security.
