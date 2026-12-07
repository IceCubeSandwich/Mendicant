# Mendicant Phase 4 Implementation Notes

Scope: PRD 5.4 Phase 4, Skill/MCP Manager, dynamic agent management,
operator slash commands, and the /metrics dashboard.

## What was added

- `db/models.py` + `alembic/versions/0003_phase4_agent_registry.py`: `AgentRecord`
  table (name PK, role, system_prompt, llm_profile_id, allowed_mcp_categories,
  skill_tags, graph_permissions JSONB, status). Persists AgentSpec definitions
  across restarts per FR-2.4.
- `db/registry.py`: PostgreSQL AgentRegistry CRUD (register, list with/without
  stopped, get, set status, rebind LLM). `spec_from_record` reconstructs an
  AgentSpec; it imports AgentSpec lazily to avoid the agents -> db -> agents cycle.
- `agents/skill_manager.py`: FR-4.2 just-in-time tool scoping. `ToolCatalog` is a
  versioned snapshot; `SkillManager.scope_for` ranks installed tools for an intent
  (category match +10, skill-tag overlap +3 per tag, spec category +1) and hard-caps
  the scope at 15 tools (DEFAULT_TOOL_LIMIT). Tools with no relevance signal are
  excluded entirely. `resolver_for` adapts the scoping output to the Phase 3
  resolver signature, so FleetRuntime can inject catalog-backed resolvers without
  touching WorkerAgent. `MCPRegistry` (FR-4.3) scans a JSON config directory,
  cold-loads without prompting, hot-reloads via `reload()` (version bump + optional
  install prompt per missing tool), and the new catalog swaps into the SkillManager
  atomically under a lock, so an in-flight scope_for never sees a mix.
- `db/intent_queue.py`: `claim_intent` gained the FR-2.4 capability filter. When a
  worker passes `categories`, the predicate is
  `allowed_mcp_categories == [] OR allowed_mcp_categories ?| ARRAY[categories]`.
  The `?|` operator is PostgreSQL's native jsonb string-existence test and works
  directly on JSONB arrays; an earlier `CAST(jsonb AS text[])` version failed at
  runtime because PostgreSQL has no jsonb -> text[] cast.
- `agents/runtime_fleet.py`: `FleetRuntime` keeps workers alive as asyncio tasks
  (Phase 3 ran a fixed gather per round). `add_worker` hot-registers a specialist
  that competes for intents immediately (FR-2.4); `stop_worker` cancels cleanly;
  `wait_quiet` blocks until the queue stays empty for N consecutive polls, which
  lets RootOrchestrator drain work while long-lived workers exist. The worker loop
  never dies on transient errors (NFR 5.3): any exception other than cancellation
  backs off and retries.
- `agents/factory.py`: `AgentFactory` is the Root tool surface for FR-2.2/FR-2.3.
  `create_agent` validates worker-only role and resolves LLM bindings against the
  pool before persisting (fail fast per FR-3.7) and hot-registering the worker.
  `rebind_llm` accepts `global` (clears the pin) or a profile id (validated);
  `scale_workers` grows/shrinks the default worker_1..N pool; `stop_agent` removes
  the runtime task and marks the record stopped.
- `agents/commands.py`: `CommandProcessor` exposes the PRD 3.3 operator controls as
  parseable commands returning text (the Phase 5 TUI binds keystrokes to this):
  `/agent list|new|llm|stop`, `/workers N`, `/llm profiles|pool|active|local-only`,
  and `/metrics`. All failures return `error: ...` text instead of raising.
- `agents/metrics.py`: `MetricsCollector` aggregates live from PostgreSQL plus the
  pool's in-memory status into a `MetricsSnapshot` (goal counts, asset/intent
  counters, findings by severity with retracted counted separately, evidence,
  tool invocations with success/error/scope-block splits and a top-5 tool list,
  pending approvals, and per-profile token/cost/latency/failure aggregates merged
  with live cooldown state). `render` produces the textual dashboard panel; both
  `/metrics` and the test suite drive the same snapshot.
- `db/usage.py`: `record_usage_event` persists `LLMUsageEvent` rows;
  `usage_hook_factory` builds the pool usage_hook that writes telemetry per call.
- `agents/llm.py`: `BindingResolutionError` now subclasses `ValueError` so the
  command processor surfaces bad bindings as text errors (Phase 3 semantics
  unchanged).
- `agents/fleet.py`: default fleet workers now pass their
  `allowed_mcp_categories` through to `claim_intent`.
- `agents/root.py`: `run_engagement` accepts an optional `FleetRuntime`; when set,
  it starts/stops the runtime around the engagement and drains work via
  `runtime.wait_quiet()` instead of a one-shot gather, so mid-session spawns
  participate in the current engagement.

## Verification

- `tests/test_phase4.py` (12 tests):
  - Skill manager: 15-tool cap under an 18-match catalog, category outranking
    tag-only matches, zero-signal tools excluded, resolver adaptation.
  - MCP registry: cold load without prompts, hot-reload with install prompt and
    version bump, atomic catalog swap visible to scope_for.
  - Capability filter: a recon worker skips an AD-restricted intent, claims the
    unrestricted one, and returns None once only restricted work remains.
  - Mid-session spawn (the Phase 4 acceptance scenario): two recon workers poll
    for 250 ms without touching an AD-only intent, then AgentFactory spawns
    worker_3 pinned to profile:openrouter_deepseek with the ad category; the
    specialist drains the intent and is recorded as its worker_id. Registry rows,
    runtime membership, and queue state all asserted.
  - Factory guards: unresolvable binding rejected with nothing persisted;
    rebind global/profile/invalid; stop marks the record stopped and hides it from
    the active listing; scale_workers grows, shrinks, and rejects negatives.
  - Commands: full /agent lifecycle, /workers, /llm profiles/pool/active/local-only,
    and error-as-text paths including unparseable input and ghost bindings.
  - Metrics: seeded engagement (goals, assets, intents, verified + retracted
    findings, evidence, success/blocked executions, pending approval) plus usage
    events and a live 429 cooldown; snapshot fields asserted exactly and the
    rendered panel checked for its key lines. `/metrics` renders both pool
    profiles even with zero recorded usage.
- Full suite: 56 tests pass (`test_pool`, `test_db_models`, `test_phase2_schema`,
  `test_intent_queue_integration`, `test_phase3_fleet`, `test_phase4`).
- Migrations 0001-0003 offline-compiled (`alembic upgrade head --sql`) and the
  model-vs-DDL drift check stay clean (the `?|` change is query-only, no schema).

## Known limitations / Phase 5 hooks

- `CommandProcessor` returns text; the textual TUI (Phase 5) renders it and binds
  keystrokes. No curses dependency yet.
- `MCPRegistry` reads static JSON definitions; live MCP server process management
  (spawn/health-check) is deferred to Phase 5 alongside the TUI status line.
- `/llm active` stores the global active reference in the processor; wiring it into
  every unbound agent's caller on the next turn is a Phase 5 runtime concern.
- The metrics panel polls on demand; a periodic refresh task lands with the TUI.
