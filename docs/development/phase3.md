# Mendicant Phase 3 Implementation Notes

Scope: PRD 5.4 Phase 3, 7-role fleet and HITL guardrails.

## What was added

- `agents/spec.py`: FR-2.1 AgentSpec (name, role, system_prompt, llm_profile_id,
  allowed_mcp_categories, skill_tags, graph_permissions) with role validation.
- `agents/scope.py`: FR-4.4 EngagementScope (allowed CIDRs with subnet containment,
  allowed domain suffixes, explicit denies) plus target extraction from tool args,
  including CIDR-shaped targets.
- `agents/hitl.py`: FR-4.5 ApprovalGate. High-impact categories (exploit, dos,
  bruteforce, credential_attack, destructive) persist a ToolApproval row and await
  an injected decider before execution. Approve and reject paths both audited.
- `agents/llm.py`: FR-3.7 binding resolution (null inherits global pool, explicit
  profile pins verified against the pool) and `pool_caller`, which routes agent
  prompts through LLMProfilePool with role priorities and `only_profile_id` pinning.
  `providers/pool.py` gained the `only_profile_id` parameter to support this without
  breaking shared slot accounting.
- `agents/decomposer.py`: Goal Decomposer. LLM-driven Goal DAG creation with JSON
  extraction; falls back to a single-goal plan so the fleet runs headless.
- `agents/planner.py`: sole intent generator. Strategy is injected (LLM in
  production, scripted in tests); default heuristic enqueues one intent per active
  goal with no open work.
- `agents/worker.py`: claims intents, runs each resolved ToolCall through
  scope guard then HITL gate then executor, persists asset nodes/edges, findings,
  and evidence, and logs every ToolExecution (blocked/rejected/success).
- `agents/report.py`: Report Writer. Markdown report grouped by severity from
  `verified_findings()` only, with evidence counts and queue telemetry.
- `agents/root.py`: Root Orchestrator. run_engagement drives
  decompose -> plan -> worker drain -> goal completion -> report, with a bounded
  round loop.
- `agents/fleet.py`: build_default_fleet wires the out-of-box topology
  (Root, Goal Decomposer, Planner, Report Writer, N workers default 2) with
  per-worker LLM bindings.

## Acceptance criteria mapping (PRD 5.4 Phase 3)

- End-to-end authorized lab run: `test_end_to_end_engagement_with_guardrails`.
  Root decomposes two goals (one nested), Planner enqueues three intents,
  2 workers drain the queue (worker_1 on the global pool, worker_2 pinned to
  profile:local_qwen), Report Writer emits a verified report.
- Zero retracted findings leaked: the test retracts the medium finding's intent
  after the run and asserts a regenerated report excludes it while the audit row
  remains (FR-4.6, verified against the Phase 2 predicate views).
- Scope validation: the out-of-scope probe intent is hard-blocked, its executor
  never runs, and ToolExecution carries blocked_by_scope=True.
- HITL gate: the exploit call is intercepted, approved by the operator decider,
  and its approval row is audited. `test_hitl_rejection_blocks_tool_but_not_engagement`
  covers the reject path.

## Design notes

- LLM and tool transports are injected. `pool_caller` is the production binding to
  llmpool; the e2e tests script both sides, which matches how the Phase 1 pool
  acceptance was verified without provider credentials.
- The Skill/MCP Manager (just-in-time <= 15 tool scoping, FR-4.2/4.3) is Phase 4;
  Phase 3 injects resolver/executor at the fleet boundary.
- Dynamic agent creation (AgentFactory, FR-2.2 to FR-2.4) and the TUI panels are
  Phase 4. AgentSpec is the schema foundation built now.

## Next

Phase 4: Skill/MCP Manager with just-in-time tool scoping and hot-reload,
agents/factory.py with PostgreSQL AgentRegistry (new `agents` table), TUI
commands (/agent, /workers, /llm), and the live /metrics dashboard panel.
