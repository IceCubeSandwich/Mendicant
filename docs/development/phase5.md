# Mendicant Phase 5 Implementation Notes

Scope: PRD Part 5, TUI panels (status bar, HITL approval queue), metrics
dashboard refresh, event deltas, and the NFR hardening that came out of
wiring them end to end.

## What was added

- `agents/events.py`: process-local `EventBus` for TUI event deltas
  (NFR 5.3). Typed events (`worker_started`, `worker_stopped`,
  `approval_requested`, `approval_decided`) fan out to sync subscribers and
  async queue subscribers; a crashing subscriber never breaks the bus.
- `agents/status.py`: `AgentStatusTracker` derives the PRD 5.1 status bar
  from PostgreSQL (running intents by worker_id, pending tool_approvals
  joined back to their claiming worker) plus the AgentRegistry and the live
  pool snapshot. Per-agent state is one of idle / running (with active
  intent id) / awaiting_approval / error / stopped. The effective LLM column
  shows `global:<pool>` or `profile:<id>`, annotated with live cooldown
  state (`[rate_limit 42s]`) for the bound profile. `awaiting_approval`
  takes display precedence over `running` because a parked worker still
  holds its intent row as running. Errors are sticky until the next
  successful run (`on_ok`) clears them.
- `agents/hitl.py`: `ApprovalQueue` is an operator-facing decider for
  `ApprovalGate`. High-impact tool calls park as committed pending rows
  (connection released before the wait per NFR 5.3), the worker sits in
  awaiting_approval, and the operator can approve (optionally editing args),
  or reject. Approving with edited args mutates the pending row before the
  gate commits, so the audit trail records exactly what ran.
- `agents/worker.py`: after a HITL approval, edited args replace the tool
  call args and scope is re-validated, so an edit can never widen past the
  engagement scope (out-of-scope edits are hard-blocked and audited). New
  `on_error`/`on_ok` hooks surface tool faults and recovery to the status
  tracker without killing the worker task.
- `agents/runtime_fleet.py`: optional `bus` publishes `worker_started` /
  `worker_stopped`; `on_error` fires from both the loop and the agent;
  `on_ok` clears sticky error state.
- `agents/metrics.py`: `MetricsCollector` gained a TTL cache
  (`min_interval_s`, `collect(force=False)`), so TUI refreshes at 1 to 2 s
  intervals cost at most one PostgreSQL round-trip per window.
- `tui/mendicant.py`: Textual operator console.
  - `MendicantScreen`: chat log + command Input bound to the Phase 4
    `CommandProcessor` (all `/agent`, `/workers`, `/llm`, `/metrics`
    commands work from the keyboard), `AgentStatusBar` (1 s refresh,
    debounced bus-event driven), dockable `MetricsPanel` (1.5 s refresh
    into the throttled collector), F2 toggles metrics, F3 opens approvals.
  - `ApprovalQueueScreen`: modal HITL drawer over chat history; lists
    pending cards with args, a=approve, e=edit args (JSON input) then
    approve, r=reject, esc=close.
  - `MendicantApp`: shell with Header/Footer.

## Textual pitfalls found while testing (textual 8.2.8)

- `Widget._render()` is an internal protocol method that must return a
  Visual. A screen method named `_render` (our card refresher) shadowed it;
  the compositor received `None` and crashed with
  `'NoneType' object has no attribute 'render_strips'`. Renamed to
  `_render_cards`.
- App-level key bindings never preempt a focused `Input`; and printable
  keys are filtered out of ancestor binding chains while an `Input` is
  focused, so `m`/`p` hotkeys were dead during command entry. Moved hotkeys
  to screen-level `Binding(..., priority=True)` on F2/F3.
- A modal screen whose widgets never receive focus is not in the key chain
  at all; the modal now mounts a `FocusableStatic` and focuses it.
- `Static()` with no initial content yields a None visual in headless
  renders; all Statics get initial text.

## Verification

- `tests/test_phase5.py` (12 tests):
  - Event bus fan-out, subscriber isolation, queue stream.
  - Approval queue: park and approve with edited args (executor runs the
    edit, audit rows match), reject path, out-of-scope edit hard-blocked.
  - Status tracker: idle/running (with intent id)/awaiting_approval states,
    global vs pinned effective LLM, cooldown annotation, sticky error
    cleared by on_ok.
  - Fault isolation: a transient executor failure surfaces via on_error,
    the worker task survives, both intents complete.
  - Metrics TTL: cached snapshot inside the window, `force=True` bypass.
  - TUI headless (`run_test`): slash commands render into the chat log,
    status bar shows the fleet, F2 toggles the metrics panel, F3 opens the
    approval drawer and `a` approves the pending card end to end.
- Full suite: 68 tests pass (Phases 1 to 5).

## Known limitations

- Root chat (non-command input) is a stub; wiring natural-language steering
  to the Root Orchestrator's LLM caller is the next milestone.
- The approval drawer edits args as raw JSON; a structured form per tool
  schema is future work.
- Metrics panel refreshes on an interval; wiring every widget to pure
  event deltas (no interval) needs richer domain events from the queue.
- `run_test`-only verification for the TUI; no PTY-level snapshot tests.
