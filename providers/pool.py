"""llmpool: multi-provider failover pool with priority slot scheduling and llmnet.

Implements Mendicant PRD Part 3:
- FR-3.5 Automatic Cooldown & Failover
- FR-3.6 Isolated Concurrency
- FR-3.9 Priority Queuing (interactive Root/HITL preempts background workers)
- FR-3.10 Opt-In Local-Only Network Policy (llmnet)

Clean-room Python implementation informed by ScopeWeaver's llmpool/llmnet
architecture. No ScopeWeaver source is copied (MIT license hygiene).
"""

from __future__ import annotations

import asyncio
import heapq
import ipaddress
import itertools
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from .usage import UsageLimits, UsageWindowTracker

# ---------------------------------------------------------------------------
# Priorities (lower value wins the slot).
# ---------------------------------------------------------------------------

PRIORITY_ROOT = 0
PRIORITY_HITL = 1
PRIORITY_WORKER = 10
PRIORITY_REPORT = 20

# ---------------------------------------------------------------------------
# Errors.
# ---------------------------------------------------------------------------


class PoolError(Exception):
    """Base error for llmpool."""


class PoolExhaustedError(PoolError):
    """Every profile in the pool is cooling down or blocked by policy."""


class LocalNetworkPolicyError(PoolError):
    """llmnet local_only mode blocked a non-loopback/non-LAN endpoint."""


# ---------------------------------------------------------------------------
# Error classification (FR-3.5).
# ---------------------------------------------------------------------------


class FailureKind(Enum):
    RATE_LIMIT = "rate_limit"
    SERVER_ERROR = "server_error"
    TIMEOUT = "timeout"
    AUTH_ERROR = "auth_error"
    #: FR-8.07: administrative ceiling hit before any provider request.
    #: Distinct from provider-side failures: nothing was sent.
    USAGE_LIMIT = "usage_limit"
    UNKNOWN = "unknown"


def classify_error(exc: BaseException) -> FailureKind:
    """Map provider exceptions onto cooldown classes.

    Understands Mitsu's ProviderRequestError message convention
    "provider request failed (NNN)" plus builtin timeout errors.
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return FailureKind.TIMEOUT
    text = str(exc).casefold()
    status = _extract_status(text)
    if status == 429:
        return FailureKind.RATE_LIMIT
    if status in (401, 403):
        return FailureKind.AUTH_ERROR
    if status is not None and 500 <= status < 600:
        return FailureKind.SERVER_ERROR
    if "could not reach the provider" in text or "timeout" in text:
        return FailureKind.TIMEOUT
    return FailureKind.UNKNOWN


def _extract_status(text: str) -> Optional[int]:
    marker = "provider request failed ("
    start = text.find(marker)
    if start == -1:
        return None
    start += len(marker)
    end = text.find(")", start)
    if end == -1:
        return None
    try:
        return int(text[start:end])
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# llmnet local-only network policy (FR-3.10).
# ---------------------------------------------------------------------------


class LLMNetPolicy:
    """Blocks outbound LLM traffic to non-loopback/non-LAN endpoints when enabled."""

    def __init__(self, local_only: bool = False) -> None:
        self.local_only = local_only

    def is_allowed(self, url: Optional[str]) -> bool:
        if not self.local_only:
            return True
        if not url:
            # No base_url means the provider default; treat as disallowed
            # because we cannot prove it stays on the local network.
            return False
        host = urlsplit(url).hostname or ""
        return host_is_local(host)

    def check_url(self, url: Optional[str]) -> None:
        if not self.is_allowed(url):
            raise LocalNetworkPolicyError(
                f"llmnet local_only=true blocked outbound LLM endpoint: {url!r}"
            )


def host_is_local(host: str) -> bool:
    """True for loopback, link-local, and private LAN addresses/names."""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_loopback or addr.is_private or addr.is_link_local)


# ---------------------------------------------------------------------------
# Profile spec (FR-3.2 / FR-3.3).
# ---------------------------------------------------------------------------


class LLMProfileSpec(BaseModel):
    id: str
    name: str
    provider: str
    model: str
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    secret_ref: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    timeout_s: float = 60.0
    max_concurrent: int = 1
    # Keyless native Ollama support.
    context_window_k: Optional[int] = None
    keep_alive: Optional[str] = None
    extra_params: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_local_ollama(self) -> bool:
        return self.provider.lower() == "ollama"


# ---------------------------------------------------------------------------
# Cooldown bookkeeping.
# ---------------------------------------------------------------------------


@dataclass
class CooldownRecord:
    profile_id: str
    kind: FailureKind
    until: float  # time.monotonic() timestamp
    attempts: int


# ---------------------------------------------------------------------------
# Priority semaphore (FR-3.9).
# ---------------------------------------------------------------------------


class PrioritySemaphore:
    """Fair semaphore whose waiters are admitted by priority, not arrival order.

    If the heap has waiters, new acquirers queue behind them even when a slot
    is free, so a later high-priority caller can never jump an earlier
    equal-or-higher-priority waiter.
    """

    def __init__(self, value: int) -> None:
        if value < 1:
            raise ValueError("PrioritySemaphore requires value >= 1")
        self._value = value
        self._heap: list[tuple[int, int, asyncio.Future[None]]] = []
        self._counter = itertools.count()
        self._lock = asyncio.Lock()

    async def acquire(self, priority: int) -> None:
        loop = asyncio.get_running_loop()
        async with self._lock:
            if self._value > 0 and not self._heap:
                self._value -= 1
                return
            fut: asyncio.Future[None] = loop.create_future()
            heapq.heappush(self._heap, (priority, next(self._counter), fut))
        await fut

    def release(self) -> None:
        if self._heap:
            _, _, fut = heapq.heappop(self._heap)
            if not fut.done():
                fut.set_result(None)
        else:
            self._value += 1

    @property
    def waiters(self) -> int:
        return len(self._heap)


# ---------------------------------------------------------------------------
# Per-profile slot: isolated concurrency + cooldown state (FR-3.5/FR-3.6).
# ---------------------------------------------------------------------------


class ProfileSlot:
    def __init__(self, profile: LLMProfileSpec) -> None:
        self.profile = profile
        self._semaphore = PrioritySemaphore(profile.max_concurrent)
        self._cooldown: Optional[CooldownRecord] = None
        # Survives cooldown expiry so consecutive failures escalate backoff;
        # only a successful call resets it.
        self._attempts = 0
        self.health = "unknown"

    def acquire(self, priority: int) -> "_SlotLease":
        return _SlotLease(self, priority)

    def apply_cooldown(self, kind: FailureKind, seconds: float) -> CooldownRecord:
        self._attempts += 1
        self._cooldown = CooldownRecord(
            profile_id=self.profile.id,
            kind=kind,
            until=time.monotonic() + seconds,
            attempts=self._attempts,
        )
        self.health = "cooldown"
        return self._cooldown

    def mark_success(self) -> None:
        self._attempts = 0
        self._cooldown = None
        self.health = "ok"

    def cooling_down(self) -> bool:
        if self._cooldown is None:
            return False
        if time.monotonic() >= self._cooldown.until:
            self._cooldown = None
            self.health = "unknown"
            return False
        return True

    def cooldown_snapshot(self) -> Optional[CooldownRecord]:
        return self._cooldown if self.cooling_down() else None

    @property
    def next_attempts(self) -> int:
        """Attempt number the next failure would record (1 on first failure)."""
        return self._attempts + 1

    @property
    def waiters(self) -> int:
        return self._semaphore.waiters


class _SlotLease:
    def __init__(self, slot: ProfileSlot, priority: int) -> None:
        self._slot = slot
        self._priority = priority

    async def __aenter__(self) -> ProfileSlot:
        await self._slot._semaphore.acquire(self._priority)
        return self._slot

    async def __aexit__(self, *exc_info: Any) -> None:
        self._slot._semaphore.release()


# ---------------------------------------------------------------------------
# Failover pool.
# ---------------------------------------------------------------------------

UsageHook = Callable[[dict[str, Any]], Awaitable[None]]
ProfileCall = Callable[[LLMProfileSpec], Awaitable[Any]]


class LLMProfilePool:
    """Ordered failover pool over LLM profiles.

    FR-3.5: 429/5xx/timeout/revoked-key responses place the profile into an
    exponential-backoff cooldown window and the request routes to the next
    healthy member without dropping the task.
    FR-3.6: every profile gets its own PrioritySemaphore, so a saturated
    local Ollama slot never blocks cloud profiles and vice versa.
    """

    def __init__(
        self,
        profiles: list[LLMProfileSpec],
        *,
        pool_id: Optional[str] = None,
        policy: Optional[LLMNetPolicy] = None,
        base_cooldown_s: float = 5.0,
        max_cooldown_s: float = 300.0,
        revoked_key_cooldown_s: float = 3600.0,
        default_usage_hook: Optional[UsageHook] = None,
        usage_limits: Optional[Any] = None,
    ) -> None:
        if not profiles:
            raise ValueError("LLMProfilePool requires at least one profile")
        self.pool_id = pool_id
        self.policy = policy or LLMNetPolicy()
        self.base_cooldown_s = base_cooldown_s
        self.max_cooldown_s = max_cooldown_s
        self.revoked_key_cooldown_s = revoked_key_cooldown_s
        self._default_usage_hook = default_usage_hook
        # FR-8.07: limits live here, in pool construction, never in
        # model-visible state; enforcement happens before any request.
        if usage_limits is None:
            usage_limits = UsageLimits()
        if not isinstance(usage_limits, UsageLimits):
            raise ValueError("usage_limits must be a UsageLimits instance")
        self.usage_limits = usage_limits
        self._usage_tracker = UsageWindowTracker(usage_limits)
        self._slots: dict[str, ProfileSlot] = {}
        for profile in profiles:
            if profile.id in self._slots:
                raise ValueError(f"duplicate profile id: {profile.id}")
            self._slots[profile.id] = ProfileSlot(profile)

    def usage_snapshot(self) -> dict[str, Any]:
        """FR-8.07 display: configured ceilings and current window usage."""
        return self._usage_tracker.snapshot()

    def set_usage_limits(self, limits: UsageLimits) -> None:
        """FR-9.04: bind administratively validated usage ceilings live.

        The rolling window restarts with the new ceilings; in-flight calls
        are not retroactively counted. Only the validated config layer
        (never model output) calls this.
        """
        if not isinstance(limits, UsageLimits):
            raise ValueError("usage_limits must be a UsageLimits instance")
        self.usage_limits = limits
        self._usage_tracker = UsageWindowTracker(limits)

    def replace_profiles(self, profiles: list[LLMProfileSpec]) -> None:
        """FR-9.04: swap the profile set after a validated config apply.

        In-flight leases hold references to their own slot objects, so a
        removed profile finishes its current call; new calls only see the
        new slot map. Cooldown state resets (documented limitation).
        """
        if not profiles:
            raise ValueError("LLMProfilePool requires at least one profile")
        slots: dict[str, ProfileSlot] = {}
        for profile in profiles:
            if profile.id in slots:
                raise ValueError(f"duplicate profile id: {profile.id}")
            slots[profile.id] = ProfileSlot(profile)
        self._slots = slots

    @property
    def profiles(self) -> list[LLMProfileSpec]:
        return [slot.profile for slot in self._slots.values()]

    def status(self) -> dict[str, dict[str, Any]]:
        """Per-profile snapshot for /llm profiles and the TUI metrics panel."""
        now = time.monotonic()
        snapshot: dict[str, dict[str, Any]] = {}
        for profile_id, slot in self._slots.items():
            cd = slot.cooldown_snapshot()
            snapshot[profile_id] = {
                "health": slot.health,
                "waiters": slot.waiters,
                "cooldown_kind": cd.kind.value if cd else None,
                "cooldown_remaining_s": max(0.0, cd.until - now) if cd else 0.0,
                "cooldown_attempts": cd.attempts if cd else 0,
            }
        return snapshot

    def cooldown_seconds(self, kind: FailureKind, attempts: int) -> float:
        if kind is FailureKind.AUTH_ERROR:
            return self.revoked_key_cooldown_s
        return min(self.base_cooldown_s * (2 ** max(0, attempts - 1)), self.max_cooldown_s)

    async def call(
        self,
        fn: ProfileCall,
        *,
        priority: int = PRIORITY_WORKER,
        agent_name: Optional[str] = None,
        usage_hook: Optional[UsageHook] = None,
        only_profile_id: Optional[str] = None,
        usage_extra: Optional[dict[str, Any]] = None,
    ) -> Any:
        """Run fn(profile) on the first healthy profile, failing over as needed.

        only_profile_id pins the call to one profile (FR-3.7 agent binding)
        while keeping the shared slot semaphore and cooldown accounting.
        usage_extra lets the transport report token counts and cost; the
        correlation id comes from the caller's correlation context (FR-8.01).
        """
        from mitsu.agents.correlation import get_correlation_id
        from mitsu.providers.usage import UsageLimitExceeded

        errors: list[str] = []
        loop = asyncio.get_running_loop()
        hook = usage_hook if usage_hook is not None else self._default_usage_hook
        # FR-8.07: administrative ceilings are checked BEFORE any provider
        # request. A refused call never touches the network; it is recorded
        # with error_class "usage_limit" so telemetry shows the refusal.
        refusal = self._usage_tracker.check()
        if refusal is not None:
            await self._emit(
                hook,
                {
                    "profile_id": "pool",
                    "pool_id": self.pool_id,
                    "agent_name": agent_name,
                    "priority": priority,
                    "ok": False,
                    "error_class": FailureKind.USAGE_LIMIT.value,
                    "latency_ms": 0.0,
                    "correlation_id": get_correlation_id(),
                },
            )
            raise UsageLimitExceeded(refusal)
        for slot in self._slots.values():
            if only_profile_id is not None and slot.profile.id != only_profile_id:
                continue
            if slot.cooling_down():
                continue
            if not self.policy.is_allowed(slot.profile.base_url):
                errors.append(f"{slot.profile.id}: blocked by llmnet local_only")
                continue
            started = loop.time()
            try:
                async with slot.acquire(priority):
                    result = await asyncio.wait_for(
                        fn(slot.profile), timeout=slot.profile.timeout_s
                    )
            except Exception as exc:
                kind = classify_error(exc)
                if kind is FailureKind.UNKNOWN:
                    raise
                cooldown = slot.apply_cooldown(
                    kind, self.cooldown_seconds(kind, slot.next_attempts)
                )
                errors.append(f"{slot.profile.id}: {kind.value} (cooldown {cooldown.until - time.monotonic():.1f}s)")
                await self._emit(
                    hook,
                    self._usage_event(slot, agent_name, priority, ok=False, error=kind.value, started=started),
                )
                continue
            slot.mark_success()
            await self._emit(
                hook,
                self._usage_event(slot, agent_name, priority, ok=True, error=None, started=started, usage_extra=usage_extra),
            )
            return result
        raise PoolExhaustedError(
            f"no healthy LLM profile available in pool {self.pool_id or '<ad hoc>'}: "
            + "; ".join(errors)
        )

    def _usage_event(
        self,
        slot: ProfileSlot,
        agent_name: Optional[str],
        priority: int,
        *,
        ok: bool,
        error: Optional[str],
        started: float,
        usage_extra: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        from mitsu.agents.correlation import get_correlation_id

        event: dict[str, Any] = {
            "profile_id": slot.profile.id,
            "pool_id": self.pool_id,
            "agent_name": agent_name,
            "priority": priority,
            "ok": ok,
            "error_class": error,
            "latency_ms": (time.monotonic() - started) * 1000.0,
            "correlation_id": get_correlation_id(),
        }
        if ok:
            # The window tracker only counts calls that actually happened.
            self._usage_tracker.record(
                (usage_extra or {}).get("cost_usd")
            )
        if usage_extra:
            event.update(usage_extra)
        return event

    @staticmethod
    async def _emit(hook: Optional[UsageHook], event: dict[str, Any]) -> None:
        if hook is None:
            return
        result = hook(event)
        if result is not None:
            await result
