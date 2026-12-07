# Phase 6.3: Live MCP Server Process Management

Implements PRD Part 4 (FR-6.3.1 through FR-6.3.7). Configured MCP servers
run as managed subprocesses with health checks, escalating-backoff restarts,
and bus-driven tool availability.

## Pieces

- `agents/mcp_process.py`:
  - `MCPServerConfig`: `{name, command, args, env, tools, restart_policy:
    {max_retries, backoff_s}}` parsed from config files (FR-6.3.1).
  - `MCPProcessManager`: spawns servers via an injectable spawn factory
    (default `asyncio.create_subprocess_exec`), tracks per-server
    `ServerStatus` (state starting/running/degraded/stopped/failed, restart
    count, last error, missed checks, pid, tool count) (FR-6.3.2).
    `start/stop/restart/stop_all/reload` are the operator-facing lifecycle;
    `reload` adds and removes servers without touching healthy ones.
  - Health checking (FR-6.3.3): `health_tick` probes every running server
    (injectable probe; default is process liveness via the subprocess
    handle). After `max_missed` (default 2) failed checks the server goes
    `degraded`, its tools are published unavailable, and it restarts after
    `backoff_s * 2^(failures-1)` (escalating). Past `max_retries`
    consecutive failures the server is `failed` and its process is
    terminated. A healthy probe resets the failure streak and republishes
    availability. `start_health_loop` runs the same tick on
    `health_interval_s` (default 15 s); tests drive `health_tick` directly
    and inject a no-op sleeper.
  - Bus events (FR-6.3.4): `mcp_server_up` / `mcp_server_down` with the
    server's tool list, published on availability transitions only (a
    repeated down while already down is not republished). This keeps
    restart sequences (down then up) clean for consumers.
- `agents/skill_manager.py`:
  - `CatalogEntry` gains `server` (tool entries reference their server by
    name); `MCPRegistry.server_configs()` scans `servers` entries across all
    config files (FR-6.3.1).
  - `SkillManager` tracks unavailable tools and excludes them from
    `scope_for`, so workers never receive tools from a dead server
    (FR-6.3.4). Wiring is one line: `bus.subscribe(skill_manager.on_bus_event)`.
- `agents/commands.py`: `/mcp servers` (name, state, tool count, restart
  count, last error, unavailable tool list), `/mcp restart <name>`,
  `/mcp reload` (re-scan server configs, hot-swap the tool catalog through
  the Skill Manager without interrupting workers) (FR-6.3.6).
- `agents/metrics.py`: the snapshot gains `mcp_servers` and
  `mcp_unavailable_tools`; the dashboard renders an `[MCP Servers]` section
  with servers by state, per-server restart counts, and the unavailable
  tool count (FR-6.3.7).

Fault isolation (FR-6.3.5) needs no new code: a server that dies mid-call
fails inside the worker's executor, is recorded as a tool error, and
follows the existing retry/requeue policy, while the health tick takes the
server's tools out of every worker's scope on the next round.

## Verification

- `tests/test_phase6_3.py`: 14 tests with a fake subprocess handle and
  scripted probes: config parsing, lifecycle states and events, degrade after
  missed checks, escalating backoff delays (2 s then 4 s), failed after
  max_retries, recovery resetting the failure streak, a real periodic health
  loop, Skill Manager exclusion end to end through the bus, the three /mcp
  commands including error-as-text paths, and the metrics MCP section.
- Full suite: 141 tests passing.
