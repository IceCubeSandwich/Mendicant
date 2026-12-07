"""PostgreSQL AgentRegistry CRUD (FR-2.4 persistence)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import AgentRecord

if TYPE_CHECKING:  # avoid agents -> db -> agents cycle
    from mitsu.agents.spec import AgentSpec


async def register_agent(session: AsyncSession, spec: "AgentSpec", status: str = "active") -> AgentRecord:
    record = AgentRecord(
        name=spec.name,
        role=spec.role,
        system_prompt=spec.system_prompt,
        llm_profile_id=spec.llm_profile_id,
        allowed_mcp_categories=list(spec.allowed_mcp_categories),
        skill_tags=list(spec.skill_tags),
        graph_permissions=dict(spec.graph_permissions),
        status=status,
    )
    session.add(record)
    await session.commit()
    return record


async def list_agents(session: AsyncSession, include_stopped: bool = True) -> list[AgentRecord]:
    stmt = select(AgentRecord).order_by(AgentRecord.created_at.asc())
    if not include_stopped:
        stmt = stmt.where(AgentRecord.status == "active")
    return (await session.execute(stmt)).scalars().all()


async def get_agent(session: AsyncSession, name: str) -> Optional[AgentRecord]:
    return (await session.execute(select(AgentRecord).where(AgentRecord.name == name))).scalar_one_or_none()


async def set_agent_status(session: AsyncSession, name: str, status: str) -> bool:
    result = await session.execute(
        update(AgentRecord).where(AgentRecord.name == name).values(status=status)
    )
    await session.commit()
    return result.rowcount > 0


async def rebind_agent_llm(session: AsyncSession, name: str, llm_profile_id: Optional[str]) -> bool:
    result = await session.execute(
        update(AgentRecord).where(AgentRecord.name == name).values(llm_profile_id=llm_profile_id)
    )
    await session.commit()
    return result.rowcount > 0


def spec_from_record(record: AgentRecord) -> "AgentSpec":
    from mitsu.agents.spec import AgentSpec

    return AgentSpec(
        name=record.name,
        role=record.role,
        system_prompt=record.system_prompt,
        llm_profile_id=record.llm_profile_id,
        allowed_mcp_categories=list(record.allowed_mcp_categories),
        skill_tags=list(record.skill_tags),
        graph_permissions=dict(record.graph_permissions),
    )
