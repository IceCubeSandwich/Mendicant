# Mendicant Phase 2 Implementation Notes

Scope: PRD 5.4 Phase 2, two-graph store and atomic queue.

## What was added

- Schema (11 tables total after Phase 1):
  - Asset Graph: `asset_nodes` (host/domain/subdomain/port/service/endpoint/credential), `asset_edges` with typed relationships. JSONB metadata with GIN indexes, idempotent upsert unique keys.
  - Exploration Graph: `goals` (Goal DAG with `parent_id` and completion criteria), `intents` (lifecycle queued/running/completed/failed/retracted), `findings` (severity ratings, verified/retracted status), `evidence` (raw tool output references).
  - Atomic queue: `intents` plus the `ix_intents_claim (status, priority, created_at)` index backing the claim query.
  - Safety audit: `tool_approvals` (HITL approval records), `tool_executions` (immutable tool run log with `blocked_by_scope`).
- Alembic migration `0002_phase2_two_graph_queue` (offline-compiled, zero drift vs models).
- `db/intent_queue.py`:
  - `claim_intent`: `SELECT ... FOR UPDATE SKIP LOCKED` on the highest-priority queued row, short transaction, claims exactly once under contention.
  - `complete_intent`, `fail_intent` (requeues while attempts remain, then failed), `retract_intent` (FR-4.6: marks intent and all derived findings retracted in one transaction).
  - `active_findings()` / `verified_findings()`: the indexed-predicate views Planner and Report Writer must use so retracted rows never leak.
  - `enqueue_intent`, `record_finding`, `add_evidence`, `queue_counts`.
- `db/assets.py`: idempotent `upsert_node` / `upsert_edge` using PostgreSQL `ON CONFLICT ... DO UPDATE` with JSONB `||` merge, plus node-type validation.
- Tests: `tests/test_phase2_schema.py` (7 offline DDL checks), `tests/test_intent_queue_integration.py` (9 live tests against embedded PostgreSQL).

## Acceptance criteria mapping (PRD 5.4 Phase 2)

- 10 workers claim intents with zero duplicates or deadlocks: `test_ten_workers_claim_without_duplicates` (25 intents, 10 concurrent workers, 25 unique claims, none left queued).
- Priority order: `test_claim_order_respects_priority_then_created_at`.
- Persistence across restarts: `test_state_persists_across_engine_restart` disposes the pool and reconnects with two fresh engines; goals/intents/findings/evidence survive.
- Intent retraction: `test_retraction_marks_findings_and_hides_them_from_queries` (audit trail keeps rows; planner/report views exclude them).
- Retry lifecycle: `test_fail_requeues_until_attempts_exhausted`.
- Idempotent graph writes: `test_node_upsert_merges_metadata`, `test_edge_upsert_is_idempotent`.

## Running the integration tests

They need an embedded PostgreSQL (`pip install pgserver`) and a writable `XDG_RUNTIME_DIR`:

```bash
XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime \
  python3 -m pytest tests/test_intent_queue_integration.py -v
```

Without pgserver the integration tests skip cleanly; everything else still runs.

## SQLAlchemy traps worth knowing (all covered by tests)

- `session.refresh()` after `commit()` autobegins a new transaction, which then collides with `session.begin()` in claim/fail/retract. Server defaults come back via RETURNING at flush; no refresh needed.
- A read (`SELECT`) autobegins a transaction too. Run reads and `session.begin()` claims on separate sessions.
- `RETURNING` on `ON CONFLICT DO UPDATE` does not populate ORM objects with merged JSONB, and the identity map returns stale instances for re-selected rows. `db/assets.py` re-reads with `populate_existing=True`.
- Backoff/attempt bookkeeping note from Phase 1 stays in `providers/pool.py`; the queue tracks `attempts` per intent separately.

## Next

Phase 3: the 7-role fleet (`agents/`: Root, Goal Decomposer, Planner, Workers, Report Writer), scope validation, and HITL approval gates wired into Mitsu's MCP execution loop.
