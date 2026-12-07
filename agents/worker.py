"""Worker agent (PRD 2.1).

Atomically claims queued intents, executes scoped tools through the scope
guard and HITL approval gate, parses outputs, and persists structured
entities, evidence, and findings.

Phase 3 wires the guardrails around an injected tool executor. Phase 4 adds
the Skill/MCP Manager for just-in-time tool scoping (<= 15 tools) against
Mitsu's real Armory.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.assets import upsert_edge, upsert_node
from mitsu.db.intent_queue import (
    claim_intent,
    complete_intent,
    fail_intent,
    record_finding,
)
from mitsu.db.models import Intent, ToolExecution

from .hitl import ApprovalGate, ToolRejected
from .policy import PolicyRejection
from .scope import EngagementScope, extract_targets


@dataclass
class ToolCall:
    name: str
    category: str
    args: dict[str, Any] = field(default_factory=dict)


#: executor(tool_call, intent) -> result payload dict (see WorkerAgent).
ToolExecutor = Callable[[ToolCall, Intent], Awaitable[dict[str, Any]]]
#: resolver(intent) -> tool calls to attempt for that intent.
ToolResolver = Callable[[Intent], Awaitable[list[ToolCall]]]


async def default_resolver(intent: Intent) -> list[ToolCall]:
    return []


class WorkerAgent:
    def __init__(
        self,
        *,
        scope: EngagementScope,
        gate: ApprovalGate,
        resolver: Optional[ToolResolver] = None,
        executor: Optional[ToolExecutor] = None,
        claim_categories: Optional[list[str]] = None,
        on_error: Optional[Callable[[str, str], None]] = None,
        on_ok: Optional[Callable[[str], None]] = None,
        policy=None,
    ) -> None:
        self._scope = scope
        self._gate = gate
        self._resolver = resolver or default_resolver
        self._executor = executor
        #: FR-2.4: capability filter used when claiming queue items.
        self._claim_categories = claim_categories
        #: on_error(worker_id, message): surfaces tool faults to the status
        #: tracker (STATE_ERROR) without killing the worker task. on_ok
        #: clears the sticky error state after a successful run.
        self._on_error = on_error
        self._on_ok = on_ok
        #: FR-7.20: when wired, an emergency stop blocks every new external
        #: action at the worker, not just high-impact categories.
        self._policy = policy

    async def run_once(self, session: AsyncSession, worker_id: str) -> bool:
        """Claim and process one intent. Returns False when the queue is empty."""
        intent = await claim_intent(session, worker_id, categories=self._claim_categories)
        if intent is None:
            return False
        try:
            await self._process(session, intent)
            await complete_intent(session, intent.id)
            if self._on_ok is not None:
                try:
                    self._on_ok(worker_id)
                except Exception:
                    pass
        except Exception as exc:  # tool failure -> retry policy handles the rest
            if self._on_error is not None:
                try:
                    self._on_error(worker_id, f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
            await fail_intent(session, intent.id, f"{type(exc).__name__}: {exc}")
        return True

    async def _process(self, session: AsyncSession, intent: Intent) -> None:
        # FR-8.01: every record this intent produces (usage events, tool
        # executions, evidence, approval rows) carries one correlation id.
        from mitsu.agents.correlation import correlation_context, new_correlation_id

        # Mint once and store on the intent so every downstream row
        # (executions, evidence, approval) stamps the same id.
        if intent.correlation_id is None:
            intent.correlation_id = new_correlation_id()
        with correlation_context(intent.correlation_id):
            for tool_call in await self._resolver(intent):
                await self._run_tool(session, intent, tool_call)

    async def _run_tool(self, session: AsyncSession, intent: Intent, tool_call: ToolCall) -> None:
        # FR-7.20: emergency stop blocks every new external action, whatever
        # the tool category. The block is audited and the intent fails.
        if self._policy is not None and self._policy.stopped:
            await self._log_execution(
                session, intent, tool_call, duration_ms=0.0,
                exit_status="blocked", blocked_by_scope=False,
            )
            raise PolicyRejection("emergency stop is in effect; external action refused")

        targets = extract_targets(tool_call.args)
        if targets and not self._scope.allows_all(targets):
            # FR-4.4: hard-blocked out-of-scope calls are logged, never run.
            await self._log_execution(
                session, intent, tool_call, duration_ms=0.0,
                exit_status="blocked", blocked_by_scope=True,
            )
            return

        approval_id: Optional[str] = None
        try:
            approval = await self._gate.check(
                session,
                tool_name=tool_call.name,
                category=tool_call.category,
                args=tool_call.args,
                intent_id=intent.id,
                correlation_id=intent.correlation_id,
            )
            approval_id = approval.id if approval else None
        except ToolRejected:
            await self._log_execution(
                session, intent, tool_call, duration_ms=0.0,
                exit_status="rejected", blocked_by_scope=False,
            )
            return

        # FR-4.5: the operator may have edited args on the approval card; the
        # edited args are what gets executed, and scope is re-validated so an
        # edit can never widen past the engagement scope.
        if approval is not None and approval.args != tool_call.args:
            tool_call.args = dict(approval.args)
            edited_targets = extract_targets(tool_call.args)
            if edited_targets and not self._scope.allows_all(edited_targets):
                await self._log_execution(
                    session, intent, tool_call, duration_ms=0.0,
                    exit_status="blocked", blocked_by_scope=True,
                )
                return

        # FR-7.14: execution binds to the exact reviewed arguments. Anything
        # that mutated approval.args after the decision invalidates the
        # approval instead of executing widened arguments.
        if approval is not None and approval.args_sha256 is not None:
            from .policy import canonical_digest

            if canonical_digest(tool_call.args) != approval.args_sha256:
                await self._log_execution(
                    session, intent, tool_call, duration_ms=0.0,
                    exit_status="rejected", blocked_by_scope=False,
                )
                return

        if self._executor is None:
            await self._log_execution(
                session, intent, tool_call, duration_ms=0.0,
                exit_status="success", blocked_by_scope=False, approval_id=approval_id,
            )
            return

        started = time.monotonic()
        payload = await self._executor(tool_call, intent)
        duration_ms = (time.monotonic() - started) * 1000.0
        await self._persist_payload(session, intent, tool_call, payload)
        await self._log_execution(
            session, intent, tool_call, duration_ms=duration_ms,
            exit_status="success", blocked_by_scope=False, approval_id=approval_id,
        )

    async def _persist_payload(
        self, session: AsyncSession, intent: Intent, tool_call: ToolCall, payload: dict
    ) -> None:
        from .evidence import record_evidence

        node_ids: dict[tuple[str, str], str] = {}
        for asset in payload.get("assets", []):
            node = await upsert_node(
                session, asset["type"], asset["value"],
                metadata=asset.get("metadata") or {}, source_intent_id=intent.id,
            )
            node_ids[(asset["type"], asset["value"])] = node.id
        for edge in payload.get("edges", []):
            src_type, src_value = edge["src"]
            dst_type, dst_value = edge["dst"]
            src_id = node_ids.get((src_type, src_value))
            dst_id = node_ids.get((dst_type, dst_value))
            if src_id and dst_id:
                await upsert_edge(
                    session, src_id, dst_id, edge["type"], metadata=edge.get("metadata") or {}
                )
        finding_id: Optional[str] = None
        first_asset = (payload.get("assets") or [None])[0]
        for finding in payload.get("findings", []):
            node_id = None
            if first_asset is not None and finding.get("attach_to_first_asset", True):
                node_id = node_ids.get((first_asset["type"], first_asset["value"]))
            row = await record_finding(
                session,
                intent_id=intent.id,
                node_id=node_id,
                title=finding["title"],
                description=finding.get("description"),
                severity=finding.get("severity", "info"),
                metadata=finding.get("metadata") or {},
                # FR-7.08: worker/tool-proposed findings are candidates;
                # nothing model-produced is ever born verified.
                candidate=True,
                engagement_id=intent.engagement_id,
            )
            finding_id = finding_id or row.id
        for evidence in payload.get("evidence", []):
            # FR-7.07: worker evidence is persisted with full provenance
            # (engagement, source, acquisition time, content digest) so it
            # can actually back a verified finding later.
            preview = evidence.get("content_preview") or ""
            await record_evidence(
                session,
                engagement_id=intent.engagement_id,
                tool_name=evidence.get("tool_name", tool_call.name),
                finding_id=evidence.get("finding_id", finding_id),
                intent_id=intent.id,
                source=evidence.get("source") or f"tool:{tool_call.name}",
                content=preview,
                ref=evidence.get("ref"),
                retention=evidence.get("retention", "standard"),
                metadata=evidence.get("metadata") or {},
                correlation_id=intent.correlation_id,
            )
        await session.commit()

    @staticmethod
    async def _log_execution(
        session: AsyncSession,
        intent: Intent,
        tool_call: ToolCall,
        *,
        duration_ms: float,
        exit_status: str,
        blocked_by_scope: bool,
        approval_id: Optional[str] = None,
    ) -> None:
        session.add(
            ToolExecution(
                intent_id=intent.id,
                approval_id=approval_id,
                tool_name=tool_call.name,
                args=tool_call.args,
                duration_ms=duration_ms,
                exit_status=exit_status,
                blocked_by_scope=blocked_by_scope,
                correlation_id=intent.correlation_id,
            )
        )
        await session.commit()
