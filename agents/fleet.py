"""Default 7-role fleet factory (PRD 2.1).

Builds the fleet out of the box: Root, Goal Decomposer, Planner, Report
Writer, and a configurable pool of workers (default 2, scalable to N).
Each worker may pin an LLM profile or inherit the global pool (FR-3.7).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from mitsu.providers.pool import LLMProfilePool

from .decomposer import GoalDecomposer
from .hitl import ApprovalGate, Decider, auto_approve
from .llm import LLMCallable
from .planner import Planner, Strategy
from .report import ReportWriter
from .root import RootOrchestrator
from .scope import EngagementScope
from .spec import (
    ROLE_GOAL_DECOMPOSER,
    ROLE_PLANNER,
    ROLE_REPORT_WRITER,
    ROLE_ROOT,
    AgentSpec,
    default_worker_spec,
)
from .worker import ToolExecutor, ToolResolver, WorkerAgent


@dataclass
class FleetConfig:
    """Out-of-box fleet wiring."""

    worker_count: int = 2
    #: Per-worker LLM bindings (FR-3.7). None entry = inherit global pool.
    worker_bindings: list[Optional[str]] = field(default_factory=list)
    scope: EngagementScope = field(default_factory=EngagementScope)
    rules_of_engagement: str = "authorized scope only"


def build_default_fleet(
    config: FleetConfig,
    *,
    session_factory,
    pool: LLMProfilePool,
    decider: Decider = auto_approve,
    resolver: Optional[ToolResolver] = None,
    executor: Optional[ToolExecutor] = None,
    planner_strategy: Optional[Strategy] = None,
    llm_for_role: Optional[dict[str, LLMCallable]] = None,
) -> tuple[RootOrchestrator, list[AgentSpec]]:
    """Build the fleet. Returns (root_orchestrator, agent_specs)."""
    llm_for_role = llm_for_role or {}
    gate = ApprovalGate(decider)

    worker_bindings = list(config.worker_bindings)
    while len(worker_bindings) < config.worker_count:
        worker_bindings.append(None)

    workers: list[WorkerAgent] = []
    specs: list[AgentSpec] = []
    for i in range(config.worker_count):
        spec = default_worker_spec(i + 1, llm_profile_id=worker_bindings[i])
        specs.append(spec)
        workers.append(
            WorkerAgent(
                scope=config.scope,
                gate=gate,
                resolver=resolver,
                executor=executor,
                claim_categories=spec.allowed_mcp_categories or None,
            )
        )

    decomposer = GoalDecomposer(llm=llm_for_role.get(ROLE_GOAL_DECOMPOSER))
    planner = Planner(strategy=planner_strategy)
    report_writer = ReportWriter(llm=llm_for_role.get(ROLE_REPORT_WRITER))

    root = RootOrchestrator(
        session_factory=session_factory,
        decomposer=decomposer,
        planner=planner,
        report_writer=report_writer,
        workers=workers,
        scope_summary=_scope_summary(config.scope),
    )

    specs.extend(
        [
            AgentSpec(name=ROLE_ROOT, role=ROLE_ROOT, graph_permissions={"all": "admin"}),
            AgentSpec(name=ROLE_GOAL_DECOMPOSER, role=ROLE_GOAL_DECOMPOSER),
            AgentSpec(name=ROLE_PLANNER, role=ROLE_PLANNER),
            AgentSpec(name=ROLE_REPORT_WRITER, role=ROLE_REPORT_WRITER),
        ]
    )
    return root, specs


def _scope_summary(scope: EngagementScope) -> str:
    parts = [f"networks: {', '.join(scope.allowed_networks) or 'none'}"]
    parts.append(f"domains: {', '.join(scope.allowed_domains) or 'none'}")
    if scope.denied_targets:
        parts.append(f"denied: {', '.join(scope.denied_targets)}")
    return "; ".join(parts)
