# Phase 9: Operator experience and administrative tooling

Status: complete. Full suite: 321 passed (PTY included), reproduced twice
consecutively. Phase 9 implements FR-9.01 through FR-9.08 (PRD section 6).
Commits: 27c5e1b (9.1), cd25848 (9.2), 4d07bd1 (9.3), b6b6a4a (9.4).

Phase exit condition check: documented operator workflows run in fixture
mode with synthetic records only; every administrative surface added or
touched in this phase is read-only with respect to assessment activity
(`admin_status`, `validate_config_file`, `check_migrations`, the
`/sessions`, `/graph`, `/evidence`, `/skills` command families); all
applicable PTY golden tests pass, and the two intentional golden changes
(metrics_toggle_120x36 timestamp normalization, slash_commands_pause_resume
paste-based typing) were reviewed and verified deterministic across
repeated runs.

## What was built

### Session browser, graph inspection, evidence review (FR-9.01..9.03, 9.1)

- `agents/inspection.py`: pure-SELECT surfaces over the engagement data
  model. `/sessions` lists prior engagements with explicit status and
  timestamps; `/sessions open <id>` renders detail without claiming
  intents, starting workers or mutating rows, so opening a session never
  restarts activity. `/graph nodes` filters by type, value and
  engagement; `/graph node <id>` shows provenance chains with status
  markers so retracted and unverified material is visibly distinct.
  `/evidence` lists and shows verification decisions and retraction
  lineage; previews pass through `redact()` by default.
- `test_phase9_1.py` asserts the inspection paths perform no writes
  (write-ahead counts compared before/after) and plants canary secrets
  to prove redaction.

### Configuration management (FR-9.04, 9.2)

- `agents/config.py`: `ConfigManager` owns a versioned JSON document
  (`version`, `profiles`, `usage_limits`, `admin`). Every change is
  validated into `ValidationIssue(path, message, fatal)` values; the
  preview is an auditable, secret-redacted diff (add/remove/change per
  profile). Applies are atomic (mkstemp, 0600, fsync, `os.replace`), are
  written to the audit log with correlation ids, and invoke the live
  binding hook only when accepted. An invalid apply changes nothing in
  memory or on disk and is audited as `config_apply_rejected`.
- `providers/pool.py`: `set_usage_limits` / `replace_profiles` apply an
  accepted document to the live pool (rebuilt usage tracker and slot
  map; in-flight leases keep their old slot references).
- Environment limits from FR-8.07 still win at bootstrap; the config
  document governs everything else. In fixture mode the binding never
  swaps the profile set, so a config apply cannot make the fixture pool
  live (FR-7.01 inertness preserved).

### Administrative CLI (FR-9.05, 9.2)

- `agents/admin.py`: `admin_status` (health plus storage counts and
  per-status intent tallies; never raises, every query is protected),
  `validate_config_file` (pure validation, no database),
  `export_diagnostics` (reuses the FR-8.05 redacted bundle), and
  `check_migrations` (alembic `ScriptDirectory` against `alembic_version`,
  anchored to the repo so any CWD works; reports pending heads and
  unknown applied revisions; never raises).
- `python -m mitsu admin status|validate-config|export-diagnostics|
  check-migrations` with `--db`/`--fixture`/`--json`. Exit codes
  0/1/2. None of these paths accept fleet, MCP, recovery or assessment
  actions.
- `/config show|validate|apply|audit` exposes the same surface in the
  TUI chat.

### Approval usability (FR-9.06, P0, 9.3)

- `tui/mendicant.py`: esc now cancels an in-progress inline or raw JSON
  edit before it closes the drawer; focus returns to the card list, the
  half-typed value is discarded, and the status line says `edit
  cancelled`. Validation and policy refusal messages render directly so
  a re-render cannot wipe them by recomputing reasons from the unedited
  form. The no-schema approve path runs `ApprovalForm.blocking_reasons`
  against the engagement scope, so approving untouched args can never
  bypass what an edit could not. Schema and raw paths enforce equivalent
  checks, verified for both out-of-range values and out-of-scope targets.
- `agents/hitl.py`: a decision racing the waiter's cleanup returns
  False instead of raising `InvalidStateError` on the finished future.
  First decide wins; the racing edit never reaches the args.
- PTY goldens `approval_edit_cancel_{80x24,120x36}` drive the real
  terminal flow: inline edit cancel, raw JSON cancel, drawer close by
  esc, command input still works, card undecided.

### Accessibility (FR-9.07, 9.4)

- PTY tests on the real terminal (transcript is ANSI-stripped, so every
  assertion is on text, not color): keyboard-only approval flow at
  80x24 (F3 opens the drawer, up/down navigate fields, `a` approves,
  esc closes) with textual status indicators (`approval requested`,
  decision line, `fleet paused`/`resumed`); readable plain-sentence
  errors at 120x36 (`error: unknown command ...`, `error: invalid
  literal ...`) and a textual metrics freshness indicator
  (`fresh source=hybrid`).

### Skills governance (FR-9.08, 9.4)

- `CatalogEntry` documents `version`, `origin`, `trust` and `permissions`
  for every installed skill; trust labels are stored verbatim so a
  typo stays visible for review instead of being silently coerced.
- Migration `0008_phase9_skills_governance` adds `skill_governance`:
  one row per installed skill recording the documented state.
- `agents/skill_governance.py`: `document_catalog` upserts documented
  state (content no-op when unchanged), `review_changes` diffs the
  live catalog against the documented state (added / removed / per-field
  changed over version, origin, trust, permissions), strictly read-only.
  Rows for removed skills are kept, not pruned: `/mcp reload` auto-documents
  after every reload and pruning would erase the removal signal before an
  operator can review it.
- `/skills` lists documented state; `/skills review` shows pending
  changes without executing anything (asserted: no tool execution rows
  appear); `/skills document` persists on demand. `/mcp reload`
  auto-documents the reloaded catalog with the bookkeeping isolated so
  it cannot undo a reload.

### PTY harness hardening (9.3/9.4, enables the golden tests above)

- `expect_fresh`: order a keystroke against a repaint (a new transcript
  occurrence) instead of matching stale content; the drawer's Input
  cursor blink repaints every 0.5 s, so quiesce-based ordering cannot
  settle while an editor is open.
- `paste` / `type_line`: text goes in as one bracketed paste (one
  `Paste` event, one repaint) instead of per-character sends racing
  the screen update timer, which baked load-dependent intermediate
  frames into goldens (observed as a full-suite-only flake).
- `normalize` masks full ISO-8601 datetimes; the hour and UTC offset
  previously leaked through and broke `metrics_toggle_120x36` under a
  different timezone.

## Requirement traceability (Phase 9)

| FR | Requirement | Status | Evidence |
|---|---|---|---|
| FR-9.01 | Session browser, read-only (P1) | passed | test_sessions_lists_prior_sessions_with_status_and_timestamps, test_opening_session_never_restarts_activity, test_inspection_commands_perform_no_writes |
| FR-9.02 | Read-only graph inspection (P1) | passed | test_graph_nodes_filter_by_type_value_and_engagement, test_graph_node_shows_provenance_and_status_marked_findings |
| FR-9.03 | Evidence review without secrets (P1) | passed | test_evidence_list_redacts_secret_canaries, test_evidence_show_includes_verification_and_retraction_lineage |
| FR-9.04 | Configuration management (P1) | passed | test_invalid_documents_flagged (27-case matrix), test_preview_shows_diff_without_secrets, test_invalid_apply_preserves_prior, test_valid_apply_persists_and_binds, test_binding_not_called_on_rejection, test_fixture_binding_keeps_inert_profile |
| FR-9.05 | Administrative CLI (P1) | passed | test_status_read_only, test_status_never_raises_on_unreachable_db, test_validate_file_ok/bad_json/semantic_errors/missing_file, test_check_migrations_happy_path/structure/read_only, test_export_redacted |
| FR-9.06 | Approval usability (P0) | passed | test_schema_and_raw_paths_refuse_equivalent_bad_edits, test_no_schema_approve_enforces_scope_equally, test_esc_cancels_inline_edit_and_keeps_drawer, test_esc_cancels_raw_json_edit_and_keeps_args, test_esc_with_no_edit_closes_drawer, test_raw_path_refusal_message_is_visible, test_racing_second_decision_is_a_noop_not_a_crash, PTY goldens approval_edit_cancel_{80x24,120x36} |
| FR-9.07 | Accessibility, PTY-covered (P1) | passed | test_pty_keyboard_only_approval_flow, test_pty_readable_errors_and_textual_freshness |
| FR-9.08 | Skills governance (P1) | passed | TestCatalogEntryGovernance (3), test_document_and_review_governance_changes, test_review_reports_trust_reclassification, test_skills_command_listing_document_and_review, test_skills_command_usage_errors, test_mcp_reload_auto_documents_governance, test_migration_adds_skill_governance_table |

No requirement is failed, blocked or deferred. The P0 gate (FR-9.06)
passes with reproducible evidence at both supported terminal sizes.

## Design decisions worth keeping

- Config validation returns issues, never raises; the same issues render
  in the TUI, the CLI and tests. Invalid applies are pure no-ops with an
  audit row, so "rejected" is distinguishable from "accepted with no
  changes" in every surface.
- `expect_fresh` (count-based ordering) beats quiesce wherever a cursor
  blink or a progress animation keeps repainting: it waits for the app to
  prove it processed earlier input, without demanding a quiet screen.
- Bracketed paste collapses typing into one message and one repaint;
  per-character sends are at the mercy of the 60 Hz update timer and
  produced load-dependent golden frames.
- Governance rows for removed skills are retained on purpose: with
  auto-documentation wired to `/mcp reload`, pruning would make
  removals unreviewable by construction.
- Trust labels are stored verbatim. A misspelled classification diffing
  as a change is more useful than a silently normalized one.

## Known limitations

- The governance table has no operator-facing delete/reconcile command;
  rows for removed skills persist until reconciled out of band (SQL).
  `/skills review` reports them as `removed` until then.
- Governance fields are operator-facing labels; nothing enforces that a
  `quarantined` skill refuses to run. That coupling belongs to a later
  phase if desired.
- The config audit log is per-process (inherited from the FR-9.04 scope);
  accepted/rejected decisions are also visible via file mtime and pool
  binding state.
- PTY goldens assume `MENDICANT_PTY_NO_TICKS` (status bar and metrics
  intervals frozen); interactive sessions repaint on their own timers by
  design.

## Reproduction

```
pip install -e . --no-deps          # plus runtime deps from pyproject
XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime python3 -m pytest tests/ -q
# expect: 321 passed (PTY included); MENDICANT_NO_PTY=1 -> fewer, PTY skipped
```

Per-phase subsets: `tests/test_phase9_1.py` (7 tests),
`tests/test_phase9_2.py` (51 tests, including the 27-case validation
matrix), `tests/test_phase9_3.py` (9, including both PTY golden sizes),
`tests/test_phase9_4.py` (11, including both PTY tests).

CLI smoke (fixture database, read-only):
```
python -m mitsu admin validate-config path/to/document.json
python -m mitsu admin status --fixture --json
python -m mitsu admin check-migrations --db $DATABASE_URL
python -m mitsu admin export-diagnostics --db $DATABASE_URL --out /tmp/bundle.json
```

Golden regeneration (review the diff, then verify two plain runs):
```
MENDICANT_REGEN_GOLDEN=1 XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime \
  python3 -m pytest tests/test_phase6_5.py tests/test_phase9_3.py -q
```
