# Regression scorecard (FR-10.08)

Fixture-based acceptance results with methodology. All fixtures are synthetic (inert tool names, loopback-scope targets, planted canary secrets as detection controls); no live assessment activity runs as part of validation. These are finite test-suite gates, not promises of zero real-world defects.

Generated: 2026-12-06T16:00:04.484631+00:00 against commit `18912f7` by `scripts/regression_scorecard.py` (observed results, not targets).

| Group | Passed | Failed | Errors | Skipped | Verdict |
|---|---|---|---|---|---|
| Fixture report accuracy | 7 | 0 | 0 | 0 | pass |
| False verification resistance | 10 | 0 | 0 | 0 | pass |
| Policy rejection correctness | 19 | 0 | 0 | 0 | pass |
| Diagnostic accuracy | 6 | 0 | 0 | 0 | pass |
| Lifecycle integrity | 8 | 0 | 0 | 0 | pass |

## Methodology per group

### Fixture report accuracy

Verification decisions are compared against fixture ground truth: reports must reconcile evidence references, attribute provenance, and never present unsuccessful work as complete.

Command: `python3 -m pytest tests/test_phase7_1.py -k report or reconciliation or verified or attribution -q`

### False verification resistance

Negative paths try to fabricate verified claims: findings can never self-mark verified, verification refuses empty, unknown, cross-engagement or drifted evidence, and retraction preserves lineage. Target count of accepted false verifications: zero.

Command: `python3 -m pytest tests/test_phase7_1.py -k never or refuses or rejects or candidate or retraction -q`

### Policy rejection correctness

The authorization boundary suite drives out-of-scope and uncredited fixture actions; every one must be refused and audited. Target permitted unauthorized actions: zero.

Command: `python3 -m pytest tests/test_phase7_2.py -q`

### Diagnostic accuracy

Diagnostics must distinguish database/application/MCP health, keep unknown fields unknown (never zero), report metric freshness, and export bundles that pass secret-scan tests with planted canaries.

Command: `python3 -m pytest tests/test_phase8.py -k diagnostic or redact or health or unknown or stale -q`

### Lifecycle integrity

Interrupted work is surfaced for review and never replayed automatically; injected transaction failures leave no partially committed records; retention, export and removal procedures do not expose unrelated engagements.

Command: `python3 -m pytest tests/test_phase7_3.py -q`

