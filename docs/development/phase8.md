# Phase 8: Provider-neutral observability

Status: complete. Full suite: 243 passed (PTY included), reproduced twice
consecutively; headless run 235 passed, 8 PTY tests skipped. Phase 8
implements FR-8.01 through FR-8.08 (PRD section 5). Commit 7d3c945.

Phase exit condition check: recorded synthetic fixture usage reconciles
with displayed usage and status (FR-8.02/8.03/8.04 tests), diagnostic
bundles pass secret-scanning tests (FR-8.05), and stale or unavailable
data is visible instead of being presented as fresh (FR-8.04/8.06 tests).

## What was built

### Correlation IDs (FR-8.01, P0)

- `agents/correlation.py`: a `ContextVar` carries one correlation id per
  unit of work, so transport signatures stay unchanged. Code paths that
  create intents mint ids (`new_correlation_id`); model output can read
  the id (it is not a secret) but cannot mint one.
- `agents/worker.py`: `_process` mints the id once, stores it on the intent
  row, and wraps the whole run in `correlation_context(...)`; every
  downstream record (ToolApproval via the gate, ToolExecution, Evidence,
  LLMUsageEvent via the pool) stamps the same id.
- `agents/hitl.py`: approval request/decision bus events publish the
  correlation id, connecting administrative events to the persisted rows.
- `providers/pool.py`: usage events stamp `get_correlation_id()` at emit
  time in the caller's task context.

### Accurate metrics, unknown not zero (FR-8.02)

- Migration `alembic/versions/20261207_0007_phase8_observability.py`
  makes `llm_usage_events.cost_usd` nullable: NULL means the provider
  reported no cost estimate.
- `agents/metrics.py`: cost renders as `unknown` (never `$0.0000`) until
  at least one costed event exists; latency renders `unknown` until the
  first event. Counts stay zero because a zero count is true data. A
  profile with no events still appears in the dashboard so "never used" is
  visible.

### Effective-binding visibility (FR-8.03)

- `/llm bindings` (agents/commands.py) renders, per configured profile,
  the configured destination (`provider@base_url`, password-redacted)
  next to the profile that actually served (from persisted usage rows),
  the most recent observed outcome and failure/call counts. Profiles
  that never served say `never served` instead of implying a binding.
- `agents/metrics.py`: per-profile `last_error_class` / `last=ok` via
  `DISTINCT ON` with an `id DESC` tiebreak so the last outcome is
  deterministic even when rows share one transaction timestamp.

### Metric freshness (FR-8.04)

- `MetricsSnapshot` carries `captured_at`, `age_s`, `stale` and
  `source="hybrid"` (PostgreSQL aggregates plus live bus deltas). A TTL
  cache hit returns the same snapshot object with refreshed age/stale
  stamps instead of silently pretending to be fresh; the render has a
  `[Freshness]` line with an explicit `STALE` marker.

### Diagnostic export (FR-8.05)

- `agents/diagnostics.py`: `build_diagnostic_bundle` returns a redacted
  service/configuration summary, bounded error history (metadata only:
  class, agent, correlation id, no bodies), failure taxonomy, health and
  version info. No raw evidence or credentials by construction; every
  string passes through `redact_obj`. `/export` emits it as JSON.

### Health and resource visibility (FR-8.06)

- `health_snapshot` reports `database` (real round-trip with latency),
  `application` (uptime, event loop) and `mcp` (per-server state, ready
  flag, restarts, unavailable tools) as distinct sections. Optional host
  metrics (psutil) report `{"available": false}` when missing or on
  error; they never influence core status. A failed database round-trip
  yields a distinct `error` section and never raises. `/health` renders
  all sections.

### Usage policy (FR-8.07, P0)

- `providers/usage.py`: `UsageLimits` (frozen dataclass) plus a
  rolling-window `UsageWindowTracker` (thread-safe). Limits live in pool
  construction, never in model-visible state.
- `providers/pool.py`: `call()` checks ceilings BEFORE any provider
  request; a refused call never touches the network and is recorded with
  `error_class "usage_limit"` against profile `pool`, then raises
  `UsageLimitExceeded`. Successful calls record window cost when the
  transport reports one. `usage_snapshot()` exposes configured ceilings,
  current window usage and a warning at the ceiling for the dashboard.
- `agents/usage.py`: `build_usage_recorder` is the pool default hook,
  persisting every usage event (with correlation id) as an immutable row.
- `agents/bootstrap.py`: `build_runtime` wires the recorder and reads
  `MENDICANT_USAGE_MAX_CALLS`, `MENDICANT_USAGE_MAX_COST_USD`,
  `MENDICANT_USAGE_WINDOW_S` once at bootstrap. No parameter on
  `pool.call` accepts limits; the frozen dataclass has no mutation path.

### Failure taxonomy (FR-8.08)

- `classify_error` maps provider failures onto `rate_limit`, `auth_error`
  (401/403), `server_error` (5xx), `timeout` and `usage_limit`, leaving
  truly unknown errors as `unknown`. The metrics collector rolls classes
  up from usage events (successful calls never appear as a failure class),
  and the render has a `[Failure Taxonomy]` section.

### TUI rendering fix

- `tui/mendicant.py`: the metrics panel now renders through
  `rich.text.Text`, bypassing console-markup parsing. Previously section
  headers that looked like valid markup tags (`[Freshness]`,
  `[Usage Limits]`, `[Findings]`, `[MCP Servers]` and others) were
  swallowed by the renderer and never reached the operator; headers
  containing `&` survived, which is why the defect went unnoticed. The
  status bar's `[fleet paused]` banner predates this fix and still
  renders without brackets; it is recorded under known limitations.

### Tests

`tests/test_phase8.py` (22 tests), all synthetic fixtures, inert loopback
targets, planted canary secrets that are detection controls only:

- FR-8.01: correlation context scoping/uniqueness; one worker run stamps
  the same id across intent, approval, execution and evidence rows; pool
  usage event carries the caller's context id into the persisted row.
- FR-8.02: cost/latency unknown until first (costed) event; counts zero
  as true data; profile with no events still listed.
- FR-8.03: `/llm bindings` distinguishes configured from served, surfaces
  the last observed failure and reconciles counts; never-served profiles
  labeled.
- FR-8.04: cached snapshots report age and STALE status; forced refresh
  re-queries (query_count check); `[Freshness]` renders.
- FR-8.05: bundle passes secret scanning (positive control first),
  excludes raw evidence, carries error history and distinct sections.
- FR-8.06: distinct health sections on a live database; graceful
  degradation against an unreachable database (error section, no raise);
  `/health` and `/export` render.
- FR-8.07: call ceiling refuses before the provider function runs;
  refusal recorded as a `usage_limit` event against `pool`; cost ceiling
  and warning snapshot; frozen limits; interface audit proves `call()` has
  no override parameter; refusals reach the error taxonomy; bootstrap
  env wiring.
- FR-8.08: classification mapping; taxonomy counts failures apart from
  success; most-recent outcome visible.

## Requirement traceability (Phase 8)

| FR | Requirement | Status | Evidence |
|---|---|---|---|
| FR-8.01 | Structured operational events with correlation IDs (P0) | passed | test_correlation_context_scopes_to_enclosed_work, test_correlation_ids_are_unique, test_worker_stamps_one_correlation_id_across_records, test_pool_usage_event_carries_caller_correlation_id |
| FR-8.02 | Accurate provider metrics; unknown stays unknown | passed | test_cost_and_latency_unknown_until_first_costed_event, test_cost_renders_actual_value_when_reported, test_profile_with_no_events_still_listed_with_zero_calls |
| FR-8.03 | Effective-binding visibility | passed | test_llm_bindings_distinguishes_configured_from_served |
| FR-8.04 | Metric freshness and stale status | passed | test_cached_snapshot_reports_age_and_stale_status |
| FR-8.05 | Redacted diagnostic export | passed | test_diagnostic_bundle_is_redacted_and_evidence_free, test_export_command_returns_json_bundle |
| FR-8.06 | Distinct db/app/mcp health; graceful degradation | passed | test_health_snapshot_reports_distinct_sections, test_health_degrades_gracefully_on_database_failure, test_health_command_renders_all_sections |
| FR-8.07 | Usage policy, not model-overridable (P0) | passed | test_call_ceiling_refuses_before_provider_request, test_cost_ceiling_and_warning_in_snapshot, test_usage_limits_frozen_and_described, test_model_output_has_no_api_to_override_limits, test_usage_refusals_survive_into_error_taxonomy, test_build_runtime_wires_usage_recorder_and_env_limits |
| FR-8.08 | Failure taxonomy; failures never labeled success | passed | test_classify_error_distinguishes_failure_classes, test_metrics_taxonomy_counts_failures_apart_from_success |

No requirement is failed, blocked or deferred. Both P0 gates (FR-8.01,
FR-8.07) pass with reproducible evidence.

## Design decisions worth keeping

- Correlation ids travel in a `ContextVar`, not in signatures: transports
  and pools stay unchanged, and the id is picked up at emit time in the
  task that owns the work. The worker stores the minted id on the intent
  row so approval, execution, evidence and usage rows all agree.
- Usage ceilings are pool-construction state checked before the slot
  loop: a refused call performs no I/O, is auditable as a `usage_limit`
  event, and cannot be reached (let alone changed) from model output.
- Freshness is a property of the snapshot, not of the query that made
  it: cache hits mutate age/stale stamps on the same object, so every
  consumer (panel, render, tests) sees identical honesty.
- `DISTINCT ON ... ORDER BY ... id DESC` makes "last outcome"
  deterministic; without the tiebreak, same-transaction rows make the
  winner arbitrary.

## Known limitations

- Provider-specific cost/latency fields remain unknown until a provider
  reports them; no local-vs-hosted preference is implied anywhere
  (per the phase exit condition).
- Host metrics depend on optional psutil; when unavailable the bundle
  says `available: false` rather than estimating.
- The policy audit log remains in-memory (carried from Phase 7);
  durable policy-affecting events live in the approval/execution rows
  and the correlation id now links them.
- The status bar's `[fleet paused]` banner is still consumed by
  console-markup parsing (pre-existing; only the metrics panel was
  fixed in this phase).
- Redaction stays pattern-based and English-centric (inherited from
  Phase 7).

## Reproduction

```
pip install -e . --no-deps          # plus runtime deps from pyproject
XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime python3 -m pytest tests/ -q
# expect: 243 passed (PTY included); MENDICANT_NO_PTY=1 -> 235 passed, 8 skipped
```

Per-phase subset: `tests/test_phase8.py` (22 tests). Golden regeneration:
`MENDICANT_REGEN_GOLDEN=1 XDG_RUNTIME_DIR=... python3 -m pytest tests/test_phase6_5.py`,
then verify determinism across two plain runs (done: metrics_toggle_120x36
regenerated for the new sections; two consecutive PTY runs passed).
