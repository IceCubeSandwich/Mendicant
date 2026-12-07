"""Agent orchestration and conversation-history helpers."""

from .runtime import AgentEvent, finish_interrupted_tools, history_from_legacy, run_agent_turn
from .spec import (
    ROLE_GOAL_DECOMPOSER,
    ROLE_PLANNER,
    ROLE_REPORT_WRITER,
    ROLE_ROOT,
    ROLE_SKILL_MANAGER,
    ROLE_WORKER,
    AgentSpec,
    default_worker_spec,
)
from .bindings import ActiveBindingManager
from .approval_form import (
    TYPE_ARRAY,
    TYPE_BOOLEAN,
    TYPE_ENUM,
    TYPE_INTEGER,
    TYPE_STRING,
    ApprovalForm,
    DiffEntry,
    FormField,
)
from .events import Event, EventBus, EventSubscription
from .factory import AgentFactory
from .fleet import FleetConfig, build_default_fleet
from .hitl import ApprovalGate, ApprovalQueue, ToolRejected, auto_approve, auto_reject
from .mcp_process import (
    STATE_DEGRADED,
    STATE_FAILED,
    STATE_RUNNING,
    STATE_STARTING,
    STATE_STOPPED,
    MCPServerConfig,
    MCPProcessManager,
    ServerStatus,
)
from .metrics import MetricsCollector, MetricsSnapshot, ProfileMetrics
from .root import EngagementResult, RootOrchestrator
from .runtime_fleet import FleetRuntime
from .scope import EngagementScope, extract_targets
from .skill_manager import CatalogEntry, MCPRegistry, SkillManager, ToolCatalog
from .status import AgentStatus, AgentStatusTracker, StatusSnapshot
from .steering import (
    CLASS_CHAT,
    CLASS_COMMAND_EQUIV,
    CLASS_STEER_OBJECTIVE,
    CLASS_STEER_SCOPE,
    CLASS_UNSAFE,
    SteeringAction,
    SteeringEngine,
    SteeringGoal,
    classify,
    render_card,
)
from .worker import ToolCall, WorkerAgent

__all__ = [
    "AgentEvent",
    "AgentFactory",
    "AgentSpec",
    "AgentStatus",
    "AgentStatusTracker",
    "ApprovalGate",
    "ApprovalQueue",
    "CatalogEntry",
    "Event",
    "EventBus",
    "EventSubscription",
    "EngagementResult",
    "EngagementScope",
    "FleetConfig",
    "FleetRuntime",
    "MCPRegistry",
    "MetricsCollector",
    "MetricsSnapshot",
    "ProfileMetrics",
    "ROLE_GOAL_DECOMPOSER",
    "ROLE_PLANNER",
    "ROLE_REPORT_WRITER",
    "ROLE_ROOT",
    "ROLE_SKILL_MANAGER",
    "ROLE_WORKER",
    "RootOrchestrator",
    "SkillManager",
    "StatusSnapshot",
    "ToolCall",
    "ToolCatalog",
    "ToolRejected",
    "WorkerAgent",
    "auto_approve",
    "auto_reject",
    "build_default_fleet",
    "default_worker_spec",
    "extract_targets",
    "finish_interrupted_tools",
    "history_from_legacy",
    "run_agent_turn",
]

