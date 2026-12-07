"""Global active LLM binding enforcement (Phase 6.4, FR-6.4.1 to FR-6.4.5).

`/llm active <profile_or_pool>` sets a runtime-held reference, not a
processor-local stub. Resolution happens per call: pinned agent profiles always
win; unbound agents route through the currently active reference, and pool
references resolve lazily so cooldown failover applies immediately
(FR-6.4.2, FR-6.4.3). Activation rejects unresolvable references and leaves
the previous active reference in place (FR-6.4.5).
"""

from __future__ import annotations

from typing import Optional

from mitsu.providers.pool import LLMProfilePool, LLMProfileSpec

from .llm import BindingResolutionError


class ActiveBindingManager:
    """Holds the global active reference and resolves effective profiles."""

    def __init__(self, pools: list[LLMProfilePool]) -> None:
        if not pools:
            raise ValueError("ActiveBindingManager requires at least one pool")
        self._pools = list(pools)
        self._active_ref: Optional[str] = None

    # -- operator surface -----------------------------------------------------

    @property
    def active_ref(self) -> Optional[str]:
        return self._active_ref

    @property
    def pools(self) -> list[LLMProfilePool]:
        return list(self._pools)

    def activate(self, ref: str) -> None:
        """FR-6.4.1/FR-6.4.5: set the global active reference, validated.

        Raises BindingResolutionError when the reference does not resolve
        against the known pools; the previous reference stays in effect.
        """
        self._resolve_ref(ref)  # validates before committing
        self._active_ref = ref

    # -- per-call resolution ----------------------------------------------------

    def resolve(self, spec_llm_profile_id: Optional[str]) -> tuple[LLMProfileSpec, str]:
        """Resolve the effective (profile, source) for one agent call.

        FR-6.4.1: explicit pins always win. FR-6.4.2: unbound agents route
        through the active reference; pool references pick the first
        healthy profile by priority order, recomputed on every call.
        """
        if spec_llm_profile_id:
            return self._resolve_profile_ref(spec_llm_profile_id)
        ref = self._active_ref
        if ref is None:
            pool = self._pools[0]
            return self._first_healthy(pool), f"pool:{pool.pool_id or 'default'}"
        return self._resolve_ref(ref)

    # -- internals --------------------------------------------------------------

    def _resolve_ref(self, ref: str) -> tuple[LLMProfileSpec, str]:
        if ref.startswith("pool:"):
            pool_id = ref.split(":", 1)[1]
            pool = self._find_pool(pool_id)
            if pool is None:
                raise BindingResolutionError(f"unknown pool {pool_id!r}")
            return self._first_healthy(pool), f"pool:{pool.pool_id or 'default'}"
        # Bare reference: a profile id/name wins; otherwise a pool id.
        try:
            return self._resolve_profile_ref(ref)
        except BindingResolutionError:
            pool = self._find_pool(ref)
            if pool is not None:
                return self._first_healthy(pool), f"pool:{pool.pool_id or 'default'}"
            raise BindingResolutionError(f"unknown profile or pool {ref!r}") from None

    def _resolve_profile_ref(self, ref: str) -> tuple[LLMProfileSpec, str]:
        profile_id = ref.split(":", 1)[1] if ref.startswith("profile:") else ref
        for pool in self._pools:
            for profile in pool.profiles:
                if profile.id == profile_id or profile.name == profile_id:
                    return profile, f"profile:{profile.id}"
        raise BindingResolutionError(f"unknown profile or pool {ref!r}")

    def _find_pool(self, pool_id: str) -> Optional[LLMProfilePool]:
        for pool in self._pools:
            if (pool.pool_id or "default") == pool_id or pool.pool_id == pool_id:
                return pool
        return None

    @staticmethod
    def _first_healthy(pool: LLMProfilePool) -> LLMProfileSpec:
        """First profile by priority order that is not in active cooldown."""
        status = pool.status()
        for profile in pool.profiles:
            st = status.get(profile.id, {})
            if not st.get("cooldown_kind"):
                return profile
        return pool.profiles[0]  # all cooling down: pool.call will queue
