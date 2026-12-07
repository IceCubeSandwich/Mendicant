"""Agent specifications for the Mendicant fleet.

FR-2.1 (AgentSpec Schema): a validated Pydantic spec containing name, role,
system_prompt, llm_profile_id (optional; null inherits the global active
config/pool), allowed_mcp_categories, skill_tags, and graph_permissions.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, model_validator

#: Fleet roles (PRD 2.1).
ROLE_ROOT = "root"
ROLE_GOAL_DECOMPOSER = "goal_decomposer"
ROLE_PLANNER = "planner"
ROLE_WORKER = "worker"
ROLE_SKILL_MANAGER = "skill_manager"
ROLE_REPORT_WRITER = "report_writer"

DEFAULT_ROLES = (
    ROLE_ROOT,
    ROLE_GOAL_DECOMPOSER,
    ROLE_PLANNER,
    ROLE_WORKER,
    ROLE_SKILL_MANAGER,
    ROLE_REPORT_WRITER,
)


class AgentSpec(BaseModel):
    name: str
    role: str
    system_prompt: str = ""
    #: FR-3.7: null means the agent inherits the global active config/pool.
    llm_profile_id: Optional[str] = None
    allowed_mcp_categories: list[str] = Field(default_factory=list)
    skill_tags: list[str] = Field(default_factory=list)
    #: e.g. {"assets": "read", "findings": "write", "intents": "none"}
    graph_permissions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> "AgentSpec":
        if not self.name.strip():
            raise ValueError("agent name must not be empty")
        if self.role not in DEFAULT_ROLES:
            raise ValueError(f"unknown role: {self.role!r}")
        return self


def default_worker_spec(index: int, llm_profile_id: Optional[str] = None) -> AgentSpec:
    return AgentSpec(
        name=f"worker_{index}",
        role=ROLE_WORKER,
        system_prompt=(
            "You are a Mendicant worker agent. Claim intents from the queue, "
            "execute only the scoped tools provided, and persist structured "
            "evidence for every claim."
        ),
        llm_profile_id=llm_profile_id,
        graph_permissions={"assets": "write", "findings": "write"},
        skill_tags=["enumeration", "exploitation"],
    )
