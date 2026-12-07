# Phase 6.5: PTY verification harness, golden files, event-driven metrics

Status: complete. Full suite: 160 passed.

Phase 6.5 adds an end-to-end PTY verification harness for the TUI
(FR-6.5.1 to FR-6.5.4, goal G-6) and upgrades the metrics collector so
the dashboard reflects domain events without waiting for the poll TTL.

## What was built

- `tests/pty_driver.py`: spawns the real Textual app inside a `ptyprocess`
  pseudo-terminal, with a `PtyApp` subclass that adds deterministic-screen
  hooks (env-gated). Debug instrumentation (key log, state probe, timer
  dump) activates only under `MENDICANT_DEBUG_KEYS` / `MENDICANT_DEBUG_STATE`.
- `tests/pty_harness.py`: transcript pump, whole-buffer ANSI normalization
  (CSI regex including `>` for the kitty keyboard protocol), `expect`,
  `type_line` (waits for the app's `> {text}` echo so a follow-up line
  never concatenates onto unsubmitted input), and `quiesce` (pumps until
  the transcript is stable for N seconds).
- `tests/golden/pty/*.txt`: six golden transcripts (boot, slash commands
  and pause/resume, agent lifecycle, approval flow, focus transitions,
  error handling). Regenerate with `MENDICANT_REGEN_GOLDEN=1`; skip PTY
  entirely with `MENDICANT_NO_PTY=1`.
- `tests/test_phase6_5.py`: 8 tests (2 headless + 6 PTY).
- `agents/metrics.py`: G-6 event-driven counters. The collector now
  accepts the bus and maintains per-event-kind counts and a live pending-
  approval counter from bus deltas, so `MetricsSnapshot.event_counts`
  and `approvals_pending` update between PG polls without extra queries.
  `close()` unsubscribes.
- `tui/mendicant.py`: two fixes found by the PTY tests.
  - `on_screen_resume` re-focuses the command line after a modal drawer
    is dismissed (without it, typing after the approval drawer goes
    nowhere).
  - `_on_bus_event` maps `approval_decided` correctly: the bus publishes
    `approved=True/False`, not `status`.

## Determinism design

Golden transcripts require a byte-stable screen. Three independent
noise sources were eliminated rather than filtered:

- AgentStatusBar's 1 s refresh interval and MetricsPanel's 1.5 s interval:
  under `MENDICANT_PTY_NO_TICKS=1` the driver monkeypatches both
  `on_mount`s to do exactly one initial render and never start the
  repeating timers. Stopping timers after creation was tried and
  abandoned: `MessagePump._timers` is a WeakSet, and cancelling a timer
  mid-tick flakily corrupted the asyncpg pool state later in the run.
  Never creating them is strictly safer.
- Input cursor blink (0.5 s interval from `Input._on_mount`): disabled
  reactively via `inp.cursor_blink = False`, which has a clean watcher
  path. Timer cancellation is avoided for the same reason as above.
- A duplicate hidden screen (see the next section) that doubled every
  widget timer.

## Hard-won Textual lessons (read before touching the TUI tests)

- `MessagePump._get_dispatch_methods` walks the whole MRO and yields
  every `on_<event>` it finds per class. A subclass override that calls
  `super().on_mount()` does not chain, it double-fires the parent
  handler. `PtyApp.on_mount` + `super().on_mount()` pushed
  MendicantScreen twice. Never call super from an `on_*` override in a
  Textual app/screen subclass.
- Textual 8.x has no public `App.on_key`. Key handling lives in
  `_on_key` + bindings dispatch. An instrumentation override that calls
  `super().on_key(event)` raises AttributeError, which `_handle_exception`
  routes to `_fatal_error()`, silently closing the message loop. The app
  exits cleanly (rc 0) and the transcript just stops. This was the root
  cause of "modal keys dead in PTY": the bug was in the test driver, not
  the app.
- XTermParser merges `esc` with a following letter within the escape
  timeout into `alt+<key>` (e.g. `\x1be`). Tests that press Escape and
  then type must pace ~0.3 s, or the first letter of the next line is
  swallowed into an alt sequence.
- Whole-buffer ANSI normalization, not per-chunk: Textual repaints by
  moving the cursor with `CSI r;1H`, so lines do not end with newlines
  and any pattern that assumes `\n` boundaries is unreliable.

## Metrics (G-6)

`MetricsCollector(pool, session_factory, min_interval_s, mcp, bus)` keeps
`event_counts: dict[str, int]` updated from every bus event, plus a live
pending-approval counter seeded on the first `approval_requested` /
`approval_decided` delta. When the live counter exists it wins over the
table count in `collect()`, because bus deltas are fresher than the TTL
window. Everything else is unchanged: the snapshot still merges PG-backed
sections (findings, evidence, tool stats, MCP servers) under the existing
cache TTL.
