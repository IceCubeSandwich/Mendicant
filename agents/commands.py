"""Headless command processor for the TUI slash commands.

Phase 4 wires the PRD operator controls as parseable commands returning
text. The textual TUI (Phase 5) binds keystrokes to execute(); tests drive
the same surface.

Supported:
  /agent list
  /agent new <name> [--llm <profile>] [--tools <cat1,cat2>] [--prompt "text"]
  /agent llm <name> <profile|global>
  /agent stop <name>
  /workers <N>
  /llm profiles
  /llm pool
  /llm bindings
  /llm active <profile_or_pool>
  /llm local-only <on|off>
  /sessions
  /sessions open <engagement_id>
  /graph nodes [--type T] [--value V] [--engagement E]
  /graph node <id>
  /evidence --engagement <id> [--finding <id>]
  /evidence show <id>
  /config show
  /config validate <path>
  /config apply <path>
  /config audit
  /skills
  /skills review
  /skills document
  /metrics
  /health
  /export
  /pause
  /resume
  /mcp servers
  /mcp restart <name>
  /mcp reload
"""

from __future__ import annotations

import shlex
from typing import Optional

from .bindings import ActiveBindingManager
from .factory import AgentFactory
from .mcp_process import MCPProcessManager
from .metrics import MetricsCollector
from .skill_manager import MCPRegistry, SkillManager
from .spec import ROLE_WORKER, AgentSpec


class CommandProcessor:
    def __init__(
        self,
        *,
        factory: AgentFactory,
        pool,
        metrics: Optional[MetricsCollector] = None,
        runtime=None,
        mcp: Optional[MCPProcessManager] = None,
        mcp_registry: Optional[MCPRegistry] = None,
        skill_manager: Optional[SkillManager] = None,
        bindings: Optional[ActiveBindingManager] = None,
        policy=None,
        session_factory=None,
        config_manager=None,
    ) -> None:
        self._factory = factory
        self._pool = pool
        self._metrics = metrics
        self._runtime = runtime
        self._bindings = bindings or getattr(runtime, "bindings", None)
        self._mcp = mcp
        self._mcp_registry = mcp_registry
        self._skill_manager = skill_manager
        self._policy = policy
        self._session_factory = session_factory or getattr(factory, "_sf", None)
        self._config = config_manager
        self._active_ref: Optional[str] = None

    async def execute(self, line: str) -> str:
        try:
            tokens = shlex.split(line)
        except ValueError as exc:
            return f"error: could not parse command: {exc}"
        if not tokens or not tokens[0].startswith("/"):
            return "error: commands start with /"
        cmd, args = tokens[0], tokens[1:]
        try:
            if cmd == "/agent":
                return await self._agent(args)
            if cmd == "/workers":
                return await self._workers(args)
            if cmd == "/llm":
                return await self._llm(args)
            if cmd == "/metrics":
                return await self._metrics_cmd()
            if cmd == "/health":
                return await self._health_cmd()
            if cmd == "/export":
                return await self._export_cmd()
            if cmd == "/pause":
                return await self._pause(resume=False)
            if cmd == "/resume":
                return await self._pause(resume=True)
            if cmd == "/stop":
                return self._stop()
            if cmd == "/sessions":
                return await self._sessions_cmd(args)
            if cmd == "/graph":
                return await self._graph_cmd(args)
            if cmd == "/evidence":
                return await self._evidence_cmd(args)
            if cmd == "/config":
                return await self._config_cmd(args)
            if cmd == "/skills":
                return await self._skills_cmd(args)
            if cmd == "/mcp":
                return await self._mcp_cmd(args)
        except (ValueError, KeyError) as exc:
            return f"error: {exc}"
        return f"error: unknown command {cmd!r}"

    # ------------------------------------------------------------------ /agent

    async def _agent(self, args: list[str]) -> str:
        if not args:
            raise ValueError("usage: /agent <list|new|llm|stop> ...")
        sub = args[0]
        if sub == "list":
            records = await self._factory.list_agents()
            if not records:
                return "no agents registered"
            lines = ["agent                  role               status    llm"]
            for r in records:
                lines.append(f"{r.name:22s} {r.role:18s} {r.status:9s} {r.llm_profile_id or 'global'}")
            return "\n".join(lines)
        if sub == "new":
            return await self._agent_new(args[1:])
        if sub == "llm":
            if len(args) != 3:
                raise ValueError("usage: /agent llm <name> <profile|global>")
            await self._factory.rebind_llm(args[1], args[2])
            return f"{args[1]} llm binding -> {args[2]}"
        if sub == "stop":
            if len(args) != 2:
                raise ValueError("usage: /agent stop <name>")
            await self._factory.stop_agent(args[1])
            return f"{args[1]} stopped"
        raise ValueError(f"unknown /agent subcommand {sub!r}")

    async def _agent_new(self, args: list[str]) -> str:
        if not args:
            raise ValueError("usage: /agent new <name> [--llm p] [--tools a,b] [--prompt t]")
        name = args[0]
        llm: Optional[str] = None
        tools: list[str] = []
        prompt = ""
        i = 1
        while i < len(args):
            flag = args[i]
            if flag == "--llm" and i + 1 < len(args):
                llm = args[i + 1]
                i += 2
            elif flag == "--tools" and i + 1 < len(args):
                tools = [t.strip() for t in args[i + 1].split(",") if t.strip()]
                i += 2
            elif flag == "--prompt" and i + 1 < len(args):
                prompt = args[i + 1]
                i += 2
            else:
                raise ValueError(f"unexpected argument {flag!r}")
        spec = AgentSpec(
            name=name,
            role=ROLE_WORKER,
            system_prompt=prompt,
            llm_profile_id=llm,
            allowed_mcp_categories=tools,
            graph_permissions={"assets": "write", "findings": "write"},
        )
        await self._factory.create_agent(spec)
        return f"agent {name} created (tools={tools or 'all unrestricted'}, llm={llm or 'global'})"

    # ---------------------------------------------------------------- /workers

    async def _workers(self, args: list[str]) -> str:
        if len(args) != 1:
            raise ValueError("usage: /workers <N>")
        n = int(args[0])
        await self._factory.scale_workers(n)
        return f"worker pool scaled to {n}"

    # -------------------------------------------------------------------- /llm

    async def _llm(self, args: list[str]) -> str:
        if not args:
            raise ValueError("usage: /llm <profiles|pool|active|local-only> ...")
        sub = args[0]
        if sub == "profiles":
            status = self._pool.status()
            lines = ["profile                health     waiters  cooldown  kind      remaining_s"]
            for profile in self._pool.profiles:
                st = status[profile.id]
                cd = st["cooldown_kind"] or "-"
                lines.append(
                    f"{profile.id:22s} {st['health']:10s} {st['waiters']:8d} "
                    f"{cd:9s} {profile.provider:9s} {st['cooldown_remaining_s']:.1f}"
                )
            return "\n".join(lines)
        if sub == "pool":
            names = [p.id for p in self._pool.profiles]
            return f"pool {self._pool.pool_id or '<ad hoc>'}: " + " -> ".join(names)
        if sub == "bindings":
            return await self._llm_bindings()
        if sub == "active":
            if len(args) != 2:
                raise ValueError("usage: /llm active <profile_or_pool>")
            ref = args[1]
            if self._bindings is not None:
                # FR-6.4.1/FR-6.4.5: enforced on the runtime's binding
                # manager; invalid refs raise and leave the previous ref.
                self._bindings.activate(ref)
            else:
                known = {p.id for p in self._pool.profiles} | {f"profile:{p.id}" for p in self._pool.profiles}
                if ref not in known:
                    raise ValueError(f"unknown profile or pool: {ref!r}")
                self._active_ref = ref
            return f"global active llm -> {ref} (unbound agents follow on next call)"
        if sub == "local-only":
            if len(args) != 2 or args[1] not in ("on", "off"):
                raise ValueError("usage: /llm local-only <on|off>")
            self._pool.policy.local_only = args[1] == "on"
            return f"llmnet local_only = {args[1] == 'on'}"
        raise ValueError(f"unknown /llm subcommand {sub!r}")

    async def _llm_bindings(self) -> str:
        """FR-8.03: configured profiles vs the destination that actually served.

        The configured column is the operator's spec. The served column comes
        from persisted usage events (the actual provider/profile that took the
        last request), never from the configured preference. Profiles that have
        never served say so instead of implying a binding exists.
        """
        from sqlalchemy import func, select
        from sqlalchemy.dialects.postgresql import distinct_on

        from mitsu.db.models import LLMUsageEvent

        from .redaction import redact_url

        if self._session_factory is None:
            raise ValueError("error: session factory not configured")
        lines = [
            "profile                configured destination        served profile          last outcome  failures  calls"
        ]
        async with self._session_factory() as session:
            last_rows = (
                await session.execute(
                    select(
                        LLMUsageEvent.profile_id,
                        LLMUsageEvent.created_at,
                        LLMUsageEvent.error_class,
                    )
                    .ext(distinct_on(LLMUsageEvent.profile_id))
                    # id desc breaks created_at ties (same-transaction rows).
                    .order_by(
                        LLMUsageEvent.profile_id,
                        LLMUsageEvent.created_at.desc(),
                        LLMUsageEvent.id.desc(),
                    )
                )
            ).all()
            last_by_profile = {r.profile_id: r for r in last_rows}
            served = {
                row.profile_id: (row.calls, row.failures)
                for row in (
                    await session.execute(
                        select(
                            LLMUsageEvent.profile_id,
                            func.count().label("calls"),
                            func.count()
                            .filter(LLMUsageEvent.error_class.is_not(None))
                            .label("failures"),
                        ).group_by(LLMUsageEvent.profile_id)
                    )
                ).all()
            }
        for profile in self._pool.profiles:
            configured = f"{profile.provider}@{redact_url(profile.base_url)}"
            last = last_by_profile.get(profile.id)
            if last is None:
                lines.append(
                    f"{profile.id:22s} {configured:28s} {'never served':22s} {'-':13s} {0:8d}  {0:5d}"
                )
                continue
            outcome = last.error_class or "ok"
            calls, failures = served.get(profile.id, (0, 0))
            lines.append(
                f"{profile.id:22s} {configured:28s} {profile.id:22s} {outcome:13s} {failures:8d}  {calls:5d}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------- /pause /resume

    async def _pause(self, *, resume: bool) -> str:
        if self._runtime is None:
            return "error: fleet runtime not configured"
        if resume:
            # Lifting an emergency stop is deliberate: /resume clears the
            # stop first, then resumes the fleet. Interrupted work stays
            # interrupted (FR-7.22); nothing replays automatically.
            cleared = self._policy is not None and self._policy.stopped
            if cleared:
                self._policy.clear_stop()
            await self._runtime.resume()
            return "fleet resumed (emergency stop cleared)" if cleared else "fleet resumed"
        await self._runtime.pause()
        return "fleet paused (in-flight work is never cancelled)"

    def _stop(self) -> str:
        """FR-7.20: operator emergency stop.

        Blocks all new external actions at the policy level (workers check
        before every tool call). In-flight intents fail closed with an
        audited block; nothing is auto-replayed after the stop lifts.
        """
        if self._policy is None:
            return "error: policy center not configured"
        self._policy.emergency_stop()
        return "emergency stop engaged: new external actions blocked"

    # -------------------------------------------------------------------- /mcp

    async def _mcp_cmd(self, args: list[str]) -> str:
        if self._mcp is None:
            return "error: mcp process manager not configured"
        if not args or args[0] == "servers":
            statuses = self._mcp.status()
            if not statuses:
                return "no mcp servers configured"
            lines = ["server                 state       ready  tools  restarts  last_error"]
            for s in statuses:
                ready = "yes" if s.ready else "no"
                lines.append(
                    f"{s.name:22s} {s.state:11s} {ready:5s} {s.tool_count:5d} "
                    f"{s.restart_count:9d}  {s.last_error or '-'}"
                )
            unavailable = self._mcp.unavailable_tools()
            lines.append(f"tools unavailable: {len(unavailable)}" + (f" ({', '.join(sorted(unavailable))})" if unavailable else ""))
            return "\n".join(lines)
        if args[0] == "restart":
            if len(args) != 2:
                raise ValueError("usage: /mcp restart <name>")
            status = await self._mcp.restart(args[1])
            return f"{status.name} restarted (state={status.state}, restarts={status.restart_count})"
        if args[0] == "reload":
            if self._mcp_registry is None:
                raise ValueError("mcp registry not configured")
            configs = await self._mcp_registry.server_configs()
            await self._mcp.reload(configs)
            catalog = await self._mcp_registry.reload()
            if self._skill_manager is not None:
                await self._skill_manager.swap_catalog(catalog)
            documented = ""
            if self._session_factory is not None:
                # FR-9.08: the reloaded catalog's governance fields are
                # documented automatically; a failure here must not undo
                # the reload.
                try:
                    from .skill_governance import document_catalog

                    count = await document_catalog(
                        catalog,
                        source=str(self._mcp_registry._config_dir),
                        session_factory=self._session_factory,
                    )
                    documented = f", governance documented for {count} skills"
                except Exception as exc:  # governance bookkeeping is advisory
                    documented = f", governance documentation failed: {exc}"
            return (
                f"reloaded: {len(configs)} server(s), "
                f"{len(catalog.installed())} tools (catalog v{catalog.version})"
                f"{documented}"
            )
        raise ValueError(f"unknown /mcp subcommand {args[0]!r}")

    # ----------------------------------------------------------------- /metrics

    async def _metrics_cmd(self) -> str:
        if self._metrics is None:
            return "error: metrics collector not configured"
        snapshot = await self._metrics.collect()
        return self._metrics.render(snapshot)

    async def _health_cmd(self) -> str:
        """FR-8.06: distinct database / application / MCP health sections."""
        if self._session_factory is None:
            return "error: session factory not configured"
        from .diagnostics import health_snapshot

        health = await health_snapshot(
            session_factory=self._session_factory, pool=self._pool, mcp=self._mcp
        )
        db = health["database"]
        app = health["application"]
        mcp = health["mcp"]
        host = health["host"]
        lines = [
            f"database: {db['status']} ({db.get('latency_ms', 0)}ms"
            + (f" error={db['error']}" if "error" in db else ")"),
            f"application: {app['status']} uptime={app['uptime_s']}s loop={app['event_loop']}",
            f"mcp: {mcp['status']}"
            + (f" servers={len(mcp['servers'])} unavailable_tools={mcp['unavailable_tools']}" if mcp["servers"] else ""),
        ]
        for server in mcp["servers"]:
            ready = "ready" if server.get("ready") else "not-ready"
            lines.append(
                f"  {server['name']}: {server['state']} {ready} restarts={server['restarts']}"
            )
        if host.get("available"):
            lines.append(
                f"host: cpu={host['cpu_percent']}% memory={host['memory_percent']}%"
            )
        else:
            lines.append("host: unknown (host metrics unavailable)")
        return "\n".join(lines)

    # ------------------------------------------- /sessions /graph /evidence

    async def _sessions_cmd(self, args: list[str]) -> str:
        """FR-9.01: read-only session browser. Opening a session never
        restarts activity: these paths only run SELECT queries."""
        if self._session_factory is None:
            return "error: session factory not configured"
        from .inspection import list_sessions, render_sessions, session_detail

        async with self._session_factory() as session:
            if not args:
                return render_sessions(await list_sessions(session))
            if args[0] != "open" or len(args) != 2:
                raise ValueError("usage: /sessions [open <engagement_id>]")
            detail = await session_detail(session, args[1])
        if detail is None:
            return f"error: no session {args[1]!r}"
        lines = [
            f"session: {detail['name']} ({detail['id']})",
            f"status: {detail['status']} (read-only inspection; activity is not restarted)",
            f"started: {detail['started_at']}  closed: {detail['closed_at'] or '-'}",
            "intents: "
            + (", ".join(f"{k}={v}" for k, v in sorted(detail["intents_by_status"].items())) or "none"),
            "findings: "
            + (", ".join(f"{k}={v}" for k, v in sorted(detail["findings_by_status"].items())) or "none"),
        ]
        return "\n".join(lines)

    async def _graph_cmd(self, args: list[str]) -> str:
        """FR-9.02: read-only graph inspection with provenance navigation."""
        if self._session_factory is None:
            return "error: session factory not configured"
        from .inspection import filter_nodes, node_neighborhood, render_nodes

        async with self._session_factory() as session:
            if args and args[0] == "node":
                if len(args) != 2:
                    raise ValueError("usage: /graph node <id>")
                neighborhood = await node_neighborhood(session, args[1])
                if not neighborhood:
                    return f"error: no node {args[1]!r}"
                lines = [
                    f"node: {neighborhood['node_type']} {neighborhood['value']}",
                    f"provenance: intent={neighborhood['source_intent_id'] or '-'} created={neighborhood['created_at']}",
                ]
                if neighborhood["edges"]:
                    lines.append("edges:")
                    for e in neighborhood["edges"]:
                        lines.append(
                            f"  {e['src']['type']}:{e['src']['value']} -[{e['type']}]-> {e['dst']['type']}:{e['dst']['value']}"
                        )
                if neighborhood["findings"]:
                    lines.append("findings (status explicit; never color-only):")
                    for f in neighborhood["findings"]:
                        lines.append(f"  {f['status_marker']} {f['severity']}: {f['title']}")
                return "\n".join(lines)
            if args and args[0] != "nodes":
                raise ValueError("usage: /graph nodes [--type T] [--value V] [--engagement E] | /graph node <id>")
            node_type = value = engagement = None
            i = 1
            while i < len(args):
                key, _, val = args[i].partition("=")
                if key == "--type":
                    node_type = val or args[i + 1]
                    if not val:
                        i += 1
                elif key == "--value":
                    value = val or args[i + 1]
                    if not val:
                        i += 1
                elif key == "--engagement":
                    engagement = val or args[i + 1]
                    if not val:
                        i += 1
                else:
                    raise ValueError(f"unknown /graph filter {args[i]!r}")
                i += 1
            nodes = await filter_nodes(
                session, node_type=node_type, value_contains=value, engagement_id=engagement
            )
        return render_nodes(nodes)

    async def _evidence_cmd(self, args: list[str]) -> str:
        """FR-9.03: evidence review; previews redacted, no raw content."""
        if self._session_factory is None:
            return "error: session factory not configured"
        import json

        from .inspection import evidence_review, list_evidence, render_evidence_list

        engagement = None
        finding = None
        show_id = None
        i = 0
        while i < len(args):
            if args[i] == "show":
                if i + 1 >= len(args):
                    raise ValueError("usage: /evidence show <id>")
                show_id = args[i + 1]
                i += 2
                continue
            key, _, val = args[i].partition("=")
            if key == "--engagement":
                engagement = val or args[i + 1]
                if not val:
                    i += 1
            elif key == "--finding":
                finding = val or args[i + 1]
                if not val:
                    i += 1
            else:
                raise ValueError(f"unknown /evidence argument {args[i]!r}")
            i += 1
        async with self._session_factory() as session:
            if show_id is not None:
                review = await evidence_review(session, show_id)
                if review is None:
                    return f"error: no evidence {show_id!r}"
                return json.dumps(review, indent=2, sort_keys=True, default=str)
            if engagement is None:
                raise ValueError("usage: /evidence --engagement <id> [--finding <id>]")
            return render_evidence_list(
                await list_evidence(session, engagement, finding_id=finding)
            )

    async def _config_cmd(self, args: list[str]) -> str:
        """FR-9.04: configuration management with validation + auditable preview."""
        if self._config is None:
            return "error: configuration management not available in this runtime"
        import json
        from pathlib import Path

        if not args or args[0] == "show":
            return self._config.render_current()
        if args[0] == "audit":
            return self._config.render_audit()
        if args[0] in ("validate", "apply"):
            if len(args) != 2:
                return f"error: usage: /config {args[0]} <path-to-json>"
            try:
                candidate = json.loads(Path(args[1]).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                return f"error: could not read candidate document: {exc}"
            if args[0] == "validate":
                issues = self._config.validate(candidate)
                lines = [self._config.preview(candidate)]
                if issues:
                    lines.append("Validation issues (not applied):")
                    lines.extend(f"  {issue.render()}" for issue in issues)
                else:
                    lines.append("Validation: ok (dry run, nothing changed)")
                return "\n".join(lines)
            result = self._config.apply(candidate)
            lines = [result.preview_text]
            if not result.ok:
                lines.append("Rejected; prior configuration preserved:")
                lines.extend(f"  {issue.render()}" for issue in result.issues)
                return "\n".join(lines)
            lines.append(
                "Applied and audited "
                f"(sections: {', '.join(result.changed_sections) or 'none'})."
            )
            return "\n".join(lines)
        return "error: usage: /config show|validate <path>|apply <path>|audit"

    async def _skills_cmd(self, args: list[str]) -> str:
        """FR-9.08: skills governance. Reviewing never executes skills."""
        from .skill_governance import (
            document_catalog,
            documented_records,
            render_changes,
            render_governance_table,
            review_changes,
        )

        if self._session_factory is None:
            return "error: session factory not configured"
        if not args:
            rows = await documented_records(self._session_factory)
            return render_governance_table(rows)
        if args == ["review"]:
            if self._skill_manager is None:
                return "error: skill manager not available in this runtime"
            catalog = self._skill_manager._catalog
            changes = await review_changes(
                catalog, session_factory=self._session_factory
            )
            return render_changes(changes)
        if args == ["document"]:
            if self._skill_manager is None:
                return "error: skill manager not available in this runtime"
            catalog = self._skill_manager._catalog
            source = (
                str(self._mcp_registry._config_dir)
                if self._mcp_registry is not None
                else "runtime"
            )
            count = await document_catalog(
                catalog, source=source, session_factory=self._session_factory
            )
            return f"documented {count} installed skills (source: {source})"
        return "error: usage: /skills | /skills review | /skills document"

    async def _export_cmd(self) -> str:
        """FR-8.05: redacted diagnostic bundle (JSON), nothing executable."""
        if self._session_factory is None:
            return "error: session factory not configured"
        import json

        from .diagnostics import build_diagnostic_bundle

        bundle = await build_diagnostic_bundle(
            session_factory=self._session_factory,
            pool=self._pool,
            mcp=self._mcp,
            policy=self._policy,
        )
        return json.dumps(bundle, indent=2, sort_keys=True, default=str)
