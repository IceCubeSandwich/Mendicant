# Phase 7: Integration, application security and evidence integrity

Status: complete. Full suite: 221 passed (PTY included), reproduced twice
consecutively. Phase 7 implements FR-7.01 through FR-7.24 (PRD section 4).

Sub-phases: 7.0 integration gate (commit a635b99), 7.1 evidence and report
correctness (51727f7), 7.2 application security and governance (9980e98),
7.3 recovery and integrity (38b4bc4).

## What was built

### 7.0 Integration gate (FR-7.01 to FR-7.05)

- `__main__.py` is the canonical entrypoint: `python -m mitsu` (installed as
  `mendicant`) boots the full runtime through `agents/bootstrap.py` with
  `--db`, `--fixture` (disposable embedded PostgreSQL via pgserver) and
  `--engagement`; `--legacy` dispatches to the inherited Mitsu companion.
  Startup and shutdown logs pass through `agents/redaction.py`.
- `alembic/versions/20261206_0006_phase7_integrity.py` adds engagements,
  verification_records, evidence provenance (source, acquired_at, sha256,
  retention), finding verification/retraction lineage, approval arg digests
  and policy revisions, and correlation ids.
- `alembic/env.py` now disposes its engine in a `finally` block: a failed
  migration previously leaked pooled connections that held the database
  open and blocked backup/restore/drop.
- `agents/mcp_process.py` performs a real newline-delimited JSON-RPC
  handshake over stdio; `ServerStatus.ready` distinguishes protocol readiness
  from process liveness, health ticks retry readiness, and spawned servers
  receive a least-privilege environment (`child_env`).
- `agents/bootstrap.py` (`build_runtime`) composes the runtime without any
  database I/O so engines bind to the serving loop; `RuntimeHandles.start()`
  owns recovery and engagement creation; `fixture_profile()` provides an
  inert loopback profile (provider `fixture`, base URL 127.0.0.1:1) and
  never falls back to vendor defaults.
- Tests: `tests/test_phase7_0.py` (16 tests): entrypoint help, legacy
  dispatch, bootstrap composition, log redaction of DSN secrets, fixture
  database creation, fresh-equals-ORM schema parity, Phase 6 to head upgrade
  with row preservation (raw Phase-6-column inserts), failed-migration
  rollback without erasure, pg_dump/pg_restore roundtrip, MCP fixture
  responsive/hung/exited classification, pinned-binding routing with
  telemetry matching the serving provider, denied-destination no-request,
  and PTY exit at 80x24 and 120x36.

### 7.1 Evidence and report correctness (FR-7.07 to FR-7.12)

- `agents/evidence.py`: `record_evidence` captures engagement, source,
  acquisition timestamp, sha256 digest of the exact bytes and retention
  class at acquisition. `verify_finding` is the only path to verified
  status and requires an explicit reviewer with method `human` or
  `deterministic`, same-engagement evidence with complete provenance, and
  binds the claim digest (wording drift is refused). `retract_finding`
  preserves author, reason, timestamp and supersedes lineage; retracted
  rows cannot be re-verified in place. `EngagementRepository` scopes every
  read to one engagement.
- `db/intent_queue.py`: `record_finding(verified=True)` raises; programmatic
  findings land as `pending` (observation) or `candidate` (model/worker
  proposal). This intentionally changed Phase 3 end-to-end behavior: worker
  findings now require the provenance path to appear as verified in
  reports (the PRD-flagged "misleading verification" risk). Phase 3 tests
  were updated accordingly.
- `agents/report.py`: engagement reports carry separate Verified /
  Unverified / Retractions sections, per-claim provenance attribution
  (reviewer, method, evidence refs), a reconciliation line ("Verified
  claims with resolvable evidence references: N/N"), MISSING REFERENCES
  warnings for dangling evidence, and a reproducible snapshot digest. All
  output passes through redaction.
- Tests: `tests/test_phase7_1.py` (18 tests) covering provenance capture,
  retention-class validation, the record_finding refusal, candidate-only
  proposals, method/empty/unknown/cross-engagement/incomplete-provenance
  refusal, claim-drift refusal, double-verification refusal, retraction
  lineage and successor verification, report sections, reconciliation
  warnings, snapshot stability and sensitivity, and work-state correctness
  (failed/interrupted/cancelled never presented as completed).

### 7.2 Application security and governance (FR-7.13 to FR-7.21)

- `agents/policy.py` (`PolicyCenter`): one code-owned object holds the scope
  (replaced in place so workers observe new rules immediately), a monotonic
  policy revision, the emergency-stop flag, and the approved MCP config
  digest. `assert_executable` refuses stopped or stale-revision executions.
  Model output, imported text, untrusted MCP responses and raw JSON edits
  cannot mutate it; they only flow through its checks.
- `agents/hitl.py`: approval rows bind `args_sha256` (recomputed after
  operator edits, so the digest always reflects the final reviewed
  arguments) and `policy_revision` at request time; post-decision policy
  validation refuses stale approvals with the reason recorded in the row.
- `agents/worker.py`: checks the emergency stop before any tool call,
  re-validates scope after operator edits, re-verifies the approval digest
  against the exact args at execution, and persists tool output through
  `record_evidence` with provenance.
- `tui/mendicant.py`: the raw JSON approval path now runs the same
  `ApprovalForm.blocking_reasons(scope)` validation as the schema form, so
  raw edits that would violate schema or scope are refused at edit time.
- `agents/redaction.py`: pattern-based redaction for key-value
  credentials, bearer tokens, AWS-style keys, private key blocks and
  authorization headers; URL/DSN password stripping; nested-object
  redaction for exports; pattern scanning for diagnostic bundles.
- `agents/commands.py`: `/stop` engages the emergency stop; `/resume`
  lifts it deliberately and reports whether it did.
- Tests: `tests/test_phase7_2.py` (19 tests) with inert RFC 5737 targets:
  smuggled-target extraction and blocking, positive in-scope control,
  deny-beats-allow, no approval request before destination authorization,
  args/revision binding, operator-edit rebinding, mid-decision scope change
  invalidation, execution-time digest tamper refusal, candidate-only tool
  output, least-privilege child env, engagement-scoped repository reads,
  redaction patterns, DSN stripping, redacted reports, stop semantics and
  worker/command stop behavior, MCP config digest drift detection.

### 7.3 Recovery and integrity (FR-7.22 to FR-7.24)

- `db/recovery.py`: `recover_interrupted` marks stale `running` intents
  `interrupted` with the review note "never auto-replayed"; idempotent;
  invoked by `RuntimeHandles.start()` so restarts surface uncertainty.
- FR-7.23 fix in `db/assets.py`: `upsert_node`/`upsert_edge` no longer
  self-commit. The worker's payload persist is a single transaction, so
  an injected mid-persist failure leaves zero partial rows (verified:
  assets, findings, evidence and executions all empty afterwards).
  `complete_intent` remains a conditional transition (`WHERE status =
  'running'`), so a stale worker cannot complete work it no longer owns
  and no path can present unfinished work as completed.
- FR-7.24 procedures: `EngagementRepository.export_bundle` (engagement-scoped,
  redacted by default; raw export requires an explicit `redact_secrets=False`
  opt-out), `purge_ephemeral_evidence` (removes only the engagement's
  `ephemeral` class), and pg_dump/pg_restore archival with lineage
  preserved, exercised per engagement with no cross-engagement exposure.
- Tests: `tests/test_phase7_3.py` (8 tests): recovery selectivity and
  idempotence, bootstrap start surfacing (rows + warning text), no-replay
  row-count invariance, payload-failure atomicity, conditional completion,
  export scoping/redaction opt-out, purge selectivity, archival roundtrip.

## Requirement traceability (Phase 7)

| FR | Requirement | Status | Evidence |
|---|---|---|---|
| FR-7.01 | Canonical entrypoint, clean install, redacted logs | passed | test_phase7_0.py::test_entrypoint_help_identifies_mendicant, test_legacy_flag_dispatches_to_inherited_companion, test_bootstrap_composes_working_runtime, test_startup_and_shutdown_logs_redact_dsn_secrets, test_fixture_mode_database_url_creates_disposable_database |
| FR-7.02 | Migration integrity | passed | test_migration_head_builds_the_full_schema, test_upgrade_from_phase6_schema_preserves_records, test_failed_migration_does_not_erase_records, test_backup_and_restore_roundtrip |
| FR-7.03 | MCP protocol validation | passed | test_mcp_responsive_fixture_becomes_ready, test_mcp_hung_process_is_live_but_not_ready, test_mcp_exited_fixture_never_advertises_tools |
| FR-7.04 | Runtime binding validation | passed | test_pinned_binding_routes_to_pinned_endpoint_and_telemetry_matches, test_denied_destination_receives_no_request |
| FR-7.05 | Terminal acceptance | passed | test_pty_exit_path[80x24,120x36] (this file) plus Phase 6.5 golden suite re-run green |
| FR-7.06 | Reconcile Phase 6 criteria | passed | Section "FR-7.06 reconciliation" below |
| FR-7.07 | Evidence provenance | passed | test_evidence_provenance_captured_at_acquisition, test_record_evidence_rejects_unknown_retention_class, test_verify_refuses_evidence_with_incomplete_provenance |
| FR-7.08 | Explicit verification states | passed | test_record_finding_can_never_mark_verified, test_proposed_findings_land_as_candidate_never_verified, test_direct_observation_lands_pending |
| FR-7.09 | Independent review | passed | test_verify_requires_human_or_deterministic_method, test_verify_refuses_empty_or_unknown_evidence, test_verify_refuses_cross_engagement_evidence, test_verify_binds_claim_digest_and_rejects_drift |
| FR-7.10 | Retraction lineage | passed | test_retraction_preserves_lineage_and_excludes_from_verified, test_retract_unknown_finding_refused, test_retract_rejects_cross_engagement_successor |
| FR-7.11 | Report reconciliation | passed | test_engagement_report_sections_and_provenance_attribution, test_report_reconciliation_flags_dangling_evidence, test_report_snapshot_digest_stable_and_sensitive_to_change |
| FR-7.12 | State correctness | passed | test_work_state_counts_each_outcome_separately, test_report_never_presents_unsuccessful_work_as_completed, test_completion_transitions_are_conditional |
| FR-7.13 | Authorization boundary | passed | test_extract_targets_finds_targets_smuggled_in_untrusted_values, test_out_of_scope_target_from_model_output_is_blocked, test_denied_list_wins_over_allowed_network, test_in_scope_target_executes |
| FR-7.14 | Approval integrity | passed | test_approval_binds_exact_args_and_policy_revision, test_operator_edit_rebinds_digest_to_final_args, test_scope_change_mid_decision_invalidates_approval, test_worker_refuses_tampered_approval_digest |
| FR-7.15 | Untrusted content isolation | passed | test_tool_output_persists_as_provenance_complete_candidate |
| FR-7.16 | Least privilege | passed | test_child_env_inherits_only_an_allowlist |
| FR-7.17 | Destination authorization before requests | passed | FR-7.13 blocked-path test asserts no ToolApproval row is created and the executor never runs |
| FR-7.18 | Engagement isolation | passed | test_repository_reads_never_cross_engagements (7.2), test_verify_refuses_cross_engagement_evidence (7.1) |
| FR-7.19 | Audit and secrets | passed | FR-7.13 blocked/rejected executions audited in tool_executions; test_redaction_covers_credential_shapes, test_redact_url_strips_dsn_password, test_scan_and_redact_obj_for_diagnostic_bundles, test_report_never_leaks_secrets_finding_text |
| FR-7.20 | Safe stop | passed | test_emergency_stop_semantics, test_worker_blocks_every_tool_category_during_stop, test_stop_and_resume_commands_drive_policy; FR-7.22 covers no auto-replay |
| FR-7.21 | Dependency and MCP trust | passed | test_mcp_config_digest_detects_configuration_drift |
| FR-7.22 | Interrupted work surfaced, never replayed | passed | test_recovery_marks_only_running_intents_interrupted, test_recovery_is_idempotent_and_never_replays, test_bootstrap_start_surfaces_interrupted_work |
| FR-7.23 | Transaction consistency | passed | test_payload_failure_leaves_no_partial_state, test_completion_transitions_are_conditional, test_failed_migration_does_not_erase_records (7.0) |
| FR-7.24 | Retention/deletion/archival/backup | passed | test_export_bundle_scoped_and_redaction_default, test_purge_ephemeral_respects_engagement_and_class, test_backup_restore_roundtrip_preserves_provenance (7.3), test_backup_and_restore_roundtrip (7.0) |

No requirement is failed, blocked or deferred. All P0 gates for Phase 7 pass
with reproducible evidence.

## FR-7.06 reconciliation: Phase 6 acceptance criteria

Each Phase 6 criterion is re-marked here against evidence re-verified during
Phase 7 (the Phase 6 "160 passed" baseline was a reported, not independently
reproduced, result; the Phase 7 suite re-runs every Phase 6 test).

- FR-6.1.1 to FR-6.1.8 (steering, scope replace, confirmation, audit, scope
  checks, pause semantics, operator log, skill governance): passed. Evidence:
  tests/test_phase6.py (20 tests) green in the Phase 7 full-suite runs; the
  in-place scope aliasing that makes FR-6.1.5 work is what Phase 7.2's
  policy revision invalidation builds on.
- FR-6.2.1 to FR-6.2.6 (approval queue, structured cards, edit trail,
  correlation with workers, high-impact interception): passed. Evidence:
  tests/test_phase6_2.py (17 tests) green; Phase 7.2 adds digest and
  revision binding on top of the same gate.
- FR-6.3.1 to FR-6.3.7 (MCP config, spawn, protocol readiness distinct from
  liveness, health, restart/backoff, stop, trust): passed. Evidence:
  tests/test_phase6_3.py (14 tests) plus Phase 7.0's hung/exited fixture
  classification and Phase 7.2's least-privilege env and config digest.
- FR-6.4.1 to FR-6.4.5 (runtime bindings, pinned/global routing, pool
  health, telemetry, policy fallback): passed. Evidence:
  tests/test_phase6_4.py (11 tests) plus Phase 7.0's mock-provider routing
  test asserting telemetry matches the provider that actually served.
- FR-6.5.1 to FR-6.5.4 (PTY harness, golden transcripts, event-driven
  metrics, terminal acceptance): passed. Evidence: tests/test_phase6_5.py
  (8 tests, 6 PTY goldens) green in both Phase 7 full-suite runs;
  FR-7.05's exit-path test adds 80x24 and 120x36 coverage.
- Phase 3 report/fleet criteria affected by the FR-7.08 behavior change
  (worker findings land as candidates): passed with updated tests.
  Evidence: tests/test_phase3_fleet.py e2e report tests now verify findings
  through the deterministic-fixture provenance path; the change is
  intentional and documented above.

Unverified results were not accepted anywhere in this reconciliation:
every mark above is backed by a named test that runs in the reproduced
221-passed suite.

## Design decisions worth keeping

- Verification is a repository-level invariant, not a UI convention:
  `record_finding` cannot verify, `verify_finding` requires provenance,
  and reports derive "verified" exclusively from engagement-scoped
  queries over verification records.
- PolicyCenter is mutated only by code paths (scope replace, stop, MCP
  config approval); every mutation bumps the revision; approvals taken
  under an old revision are void at decision time and at execution time.
- Transaction boundaries are explicit: engine-per-test schema resets in
  fixtures, single-commit payload persistence in the worker, conditional
  status transitions in the queue, and alembic engine disposal in
  finally blocks.
- Golden PTY transcripts are regenerated only via
  `MENDICANT_REGEN_GOLDEN=1` and verified deterministic across runs
  before commit.

## Known limitations

- Redaction is pattern-based and English-centric; it is a last-line
  defense, not a policy check (agents/redaction.py docstring).
- The in-memory policy audit log is not yet persisted to the database;
  the durable audit trail for policy-affecting events currently lives in
  the tool_approvals/tool_executions rows and the alembic-stamped schema.
  (Phase 8 observability work is expected to persist policy audit events.)
- `record_evidence` provenance is enforced at verification time for
  manually inserted rows; acquisition-time APIs always set it.
- Cross-engagement isolation is enforced at the repository and worker
  layers; raw database access by an operator is outside the trust boundary
  by definition.

## Reproduction

```
pip install -e . --no-deps          # plus runtime deps from pyproject
XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime python3 -m pytest tests/ -q
# expect: 221 passed (PTY included); MENDICANT_NO_PTY=1 skips 8 PTY tests
```

Per-phase subsets: tests/test_phase7_0.py (16), test_phase7_1.py (18),
test_phase7_2.py (19), test_phase7_3.py (8). Golden regeneration:
`MENDICANT_REGEN_GOLDEN=1 XDG_RUNTIME_DIR=... python3 -m pytest tests/test_phase6_5.py`.
