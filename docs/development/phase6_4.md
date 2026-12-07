# Phase 6.4: Global Active LLM Enforcement

Implements PRD Part 5 (FR-6.4.1 through FR-6.4.5). `/llm active` is no
longer a processor-local stub: the active reference lives on the runtime's
binding manager and every unbound agent resolves through it, per call.

## Pieces

- `agents/bindings.py`: `ActiveBindingManager` holds the ordered list of
  `LLMProfilePool`s and the active reference.
  - `activate(ref)` validates first, then commits: a bad reference raises
    `BindingResolutionError` and the previous active reference stays in
    effect (FR-6.4.5). Bare references resolve as a profile id/name first,
    then as a pool id; `pool:<id>` and `profile:<id>` prefixes are explicit.
  - `resolve(spec_llm_profile_id)` is per-call (FR-6.4.3: rebinding takes
    effect on the next call, no task restart). Pinned profiles always win
    and resolve across every known pool (FR-6.4.1). Unbound agents route
    through the active reference; with no activation they follow the default
    pool, matching `resolve_binding` semantics. Pool references pick the
    first profile by priority order that is not in active cooldown,
    recomputed on every call so cooldown failover shows up immediately
    (FR-6.4.2); when every member is cooling down the first profile is
    returned and the pool queues, as before.
- `agents/runtime_fleet.py`: `FleetRuntime` accepts `bindings=` and exposes
  `resolve_llm(spec)`, the single enforcement point worker caller
  construction goes through.
- `agents/commands.py`: `/llm active` delegates to the runtime's binding
  manager when one is configured (falling back to the Phase 4 single-pool
  validation otherwise). Errors stay in the error-as-text contract.
- `agents/status.py`: with a binding manager, the tracker renders unbound
  agents as `global:<active_ref> -> <resolved profile id>`, re-resolved on
  every snapshot so cooldown annotations from the live pool status stay
  accurate (FR-6.4.4). Pinned agents are unchanged (`profile:<id>`).

## Verification

- `tests/test_phase6_4.py`: 11 tests covering default resolution, pins
  winning over any activation (with and without prefix), pool references,
  unknown-ref rejections, activation failure keeping the previous reference,
  lazy cooldown failover (a profile entering cooldown is skipped on the next
  resolution), runtime enforcement without restart, `/llm active` including
  both failure paths, and status rendering for unbound and pinned agents
  under two different activations.
- Full suite: 152 tests passing.
