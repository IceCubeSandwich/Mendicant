# Phase 6.1: Root Chat Steering and Live Engagement Control

Implements PRD Part 2 (FR-6.1.1 through FR-6.1.8). The Root Orchestrator's
natural-language surface: classify, confirm, apply, audit.

## Pieces

- `db/models.py`: `SteeringEvent` table (operator input, classification,
  action JSONB, confirmed, applied, created_at) plus migration
  `0004_phase6_steering_events` with a `(confirmed, created_at)` index for
  the report appendix query.
- `agents/steering.py`:
  - `SteeringAction` / `SteeringGoal`: validated dataclasses. Free text never
    mutates scope or goals directly (FR-6.1.2); `steer_scope` carries full
    replacement sets (omitted field = unchanged), invalid CIDRs are rejected
    at construction.
  - `classify(llm, text)`: prompt-driven classification with a strict JSON
    contract (FR-6.1.1). Any failure (LLM error, malformed JSON, schema
    violation) degrades to `chat` carrying the operator's line, so the TUI
    never blocks.
  - `render_card(action, scope)`: compact confirmation diff (added/removed
    lines per rule set, `+ goal:` lines for objectives) with the y/n hint
    (FR-6.1.3).
  - `SteeringEngine`: one confirmation pending at a time. `handle_input`
    classifies, persists the audit row, and returns the root> response.
    `confirm(apply)` settles the pending card, applies under the engine's
    asyncio lock, and marks the row confirmed/applied (FR-6.1.4).
- `agents/scope.py`: `EngagementScope.replace(...)` rebuilds the compiled
  network list before publishing the new rule set, so a bad rule set never
  half-applies. The swap is in place: every worker holds a reference to the
  same instance and sees it on the next scope check (FR-6.1.5). Because
  `allows()` is synchronous and contains no awaits, asyncio cannot
  interleave a read inside a swap; the lock serializes concurrent writers.
- `agents/runtime_fleet.py`: `pause()` / `resume()` and a `paused` flag.
  Paused worker loops sleep instead of claiming, so the fleet drains to idle
  without cancelling in-flight executions (FR-6.1.6). Bus events
  `fleet_paused` / `fleet_resumed` feed the chat log.
- `agents/commands.py`: `/pause` and `/resume` return text through the same
  error-as-text contract as the other slash commands.
- `agents/status.py`: `StatusSnapshot.paused`; render prepends
  `[fleet paused]` to the status bar.
- `tui/mendicant.py`:
  - Non-command lines route through the steering engine; every root answer is
    logged with a `root>` prefix (FR-6.1.7).
  - Confirmation cards settle via a bare `y` / `n` line or `/confirm` /
    `/cancel`. This is a deliberate deviation from raw y/n keystrokes:
    Textual filters printable keys out of ancestor binding chains while the
    command Input is focused, so a screen-level `y` binding would need
    `priority=True` and would steal every `y` typed into chat. Routing the
    confirm through the Input echoes the keystroke and is functionally
    identical; `/confirm` remains for scripts.
  - Bus notifications interleave with their own prefixes: `hitl>` approval
    requests/decisions, `fleet>` worker start/stop and pause/resume.
- `agents/report.py`: write_report appends a `## Steering Log` section citing
  confirmed steering events (discarded or unconfirmed rows never appear).

## Verification

- `tests/test_phase6.py`: 20 tests covering action validation, classifier
  parsing and both fallback paths, confirmation/discard flows, goal insertion,
  pause halting claims and resume re-enabling them, `/pause`/`/resume`
  command text plus the status banner, the report appendix (confirmed-only
  citation, empty state), and a headless TUI run of the full chat loop
  (chat prefix, card render, y applies live, pause banner).
- Full suite: 110 tests passing.
