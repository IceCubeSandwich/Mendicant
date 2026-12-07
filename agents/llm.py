"""Bind agents to LLM profiles and pools (FR-3.7 / FR-3.8).

An agent either pins a specific LLM profile id or leaves the binding null
to inherit the global active pool. The actual request transport is injected:
tests script it, production supplies a caller built on mitsu.providers.
"""

from __future__ import annotations

from typing import Awaitable, Callable, Optional

from mitsu.providers.pool import (
    PRIORITY_ROOT,
    PRIORITY_WORKER,
    LLMProfilePool,
    LLMProfileSpec,
)

#: prompt_fn(profile, prompt) -> completion text.
PromptFn = Callable[[LLMProfileSpec, str], Awaitable[str]]
LLMCallable = Callable[[str], Awaitable[str]]

#: Priorities per role for FR-3.9 slot scheduling.
ROLE_PRIORITY = {
    "root": PRIORITY_ROOT,
    "goal_decomposer": PRIORITY_ROOT,
    "planner": PRIORITY_ROOT,
    "worker": PRIORITY_WORKER,
    "skill_manager": PRIORITY_WORKER,
    "report_writer": PRIORITY_WORKER,
}


class BindingResolutionError(ValueError):
    """Agent LLM binding does not resolve against the global pool."""


def resolve_binding(
    spec_llm_profile_id: Optional[str],
    global_pool: LLMProfilePool,
) -> tuple[LLMProfileSpec, str]:
    """Resolve FR-3.7: explicit profile/pool binding or global fallback.

    Returns (profile, source) where source is "profile:<id>", "pool:<id>",
    or "global". Pinned profiles must exist in the pool.
    """
    if spec_llm_profile_id is None:
        first = global_pool.profiles[0]
        pool_id = global_pool.pool_id or "default"
        return first, f"pool:{pool_id}"
    if spec_llm_profile_id.startswith("profile:"):
        profile_id = spec_llm_profile_id.split(":", 1)[1]
    else:
        profile_id = spec_llm_profile_id
    for profile in global_pool.profiles:
        if profile.id == profile_id or profile.name == profile_id:
            return profile, f"profile:{profile.id}"
    raise BindingResolutionError(
        f"agent binding {spec_llm_profile_id!r} does not match any profile in the pool"
    )


def pool_caller(
    pool: LLMProfilePool,
    prompt_fn: PromptFn,
    *,
    agent_name: str,
    role: str,
    profile: LLMProfileSpec,
) -> LLMCallable:
    """Build an async callable(prompt) -> text routed through the pool."""

    async def call(prompt: str) -> str:
        return await pool.call(
            lambda p: prompt_fn(p, prompt),
            priority=ROLE_PRIORITY.get(role, PRIORITY_WORKER),
            agent_name=agent_name,
            only_profile_id=profile.id,
        )

    return call
