# Mendicant Phase 1 Implementation Notes

Scope: PRD 5.4 Phase 1, PostgreSQL schema and llmpool core.

## What was added

- `mitsu/db/` (new package):
  - `models.py`: SQLAlchemy 2.0 async models for `llm_profiles`, `llm_pools`, `llm_usage_events` (Phase 1 subset of PRD 4.1).
  - `base.py`: async engine factory with bounded asyncpg pools (pool_min_size=4, pool_max_size=20), URL resolution from `MENDICANT_DATABASE_URL` then `MITSU_DATABASE_URL`.
- `mitsu/providers/pool.py`: clean-room llmpool implementation.
  - FR-3.5: 429/5xx/timeout/401/403 classification, exponential-backoff cooldown, ordered failover, `PoolExhaustedError` when no healthy profile remains.
  - FR-3.6: per-profile `PrioritySemaphore`, so a saturated 1-slot local Ollama profile never blocks other profiles.
  - FR-3.9: priority queueing. `PRIORITY_ROOT` (0) and `PRIORITY_HITL` (1) preempt `PRIORITY_WORKER` (10) and `PRIORITY_REPORT` (20) on slot release.
  - FR-3.10: `LLMNetPolicy` local_only mode blocks non-loopback/non-LAN endpoints at pool routing time.
  - `status()` snapshot for the future `/llm profiles` TUI command and metrics panel.
- `alembic.ini`, `alembic/env.py` (async), `alembic/versions/0001_phase1_llm_core.py`.
- `config/agents.yaml`: bootstrap config per PRD 3.5.
- `pyproject.toml`: renamed to `mendicant` 0.1.0, added `SQLAlchemy[asyncio]`, `asyncpg`, `alembic`, `PyYAML`, `mendicant` console script, `mitsu.db` package mapping.
- Tests: `tests/test_pool.py` (17 tests), `tests/test_db_models.py` (5 tests). 22 passing.

## Acceptance criteria mapping (PRD 5.4 Phase 1)

- Simulated 429 triggers automatic cooldown and failover: `test_429_triggers_cooldown_and_failover`.
- 5xx and timeout cooldown: `test_5xx_and_timeout_cooldown`, `test_classify_status_codes`.
- Revoked key handling: `test_revoked_key_gets_long_cooldown`.
- local_only=true blocks cloud endpoints: `test_local_only_blocks_cloud_endpoints`, `test_pool_routes_past_blocked_profiles_under_local_only`, `test_pool_exhausted_when_local_only_blocks_everything`.
- Root priority preempts queued Worker on 1-slot Ollama: `test_root_priority_preempts_queued_worker_on_one_slot`.
- Per-profile concurrency isolation: `test_per_profile_concurrency_isolation`.

A live multi-provider run (Anthropic + OpenRouter + keyless Ollama) requires real credentials and a running Ollama; the pool logic is verified against the same error surface Mitsu providers raise (`provider request failed (NNN)`, timeouts).

## How to run

```bash
pip install -e .                      # from the repo root
python3 -m pytest tests/test_pool.py tests/test_db_models.py -v

# Database (requires a local PostgreSQL server):
export MENDICANT_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/mendicant
python3 -m alembic upgrade head
```

## Notes and deviations

- Modules keep the `mitsu.*` import path for now. A full module rename to `mendicant.*` is deferred to a later phase to keep the fork diff reviewable.
- No SQLite anywhere, including tests: model tests compile DDL with the PostgreSQL dialect offline.
- The `usage_hook` in `LLMProfilePool.call()` is the insertion point for persisting `llm_usage_events` rows once the runtime agent layer lands in Phase 3.
- Backoff attempts survive cooldown expiry and reset only on a successful call, so consecutive failures escalate 5s, 10s, 20s ... capped at 300s. Auth errors (401/403) use a fixed 3600s revoked-key cooldown.
