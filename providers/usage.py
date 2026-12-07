"""Usage policy primitives for the LLM pool (Phase 8, FR-8.07).

`UsageLimits` are administrative ceilings (calls and/or cost over a rolling
window). They live in pool construction, never in model-visible state, so
model instructions cannot override them. Enforcement happens in the pool
before any provider request; a refused call never touches the network and
is recorded with error_class "usage_limit".
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class UsageLimits:
    """Administrative ceilings. None means unlimited for that dimension."""

    max_calls_per_window: Optional[int] = None
    window_s: float = 3600.0
    max_cost_usd_per_window: Optional[float] = None

    def describe(self) -> dict[str, Any]:
        return {
            "max_calls_per_window": self.max_calls_per_window,
            "window_s": self.window_s,
            "max_cost_usd_per_window": self.max_cost_usd_per_window,
        }


class UsageWindowTracker:
    """Rolling window accounting for one pool instance."""

    def __init__(self, limits: UsageLimits) -> None:
        self.limits = limits
        self._lock = threading.Lock()
        self._calls = 0
        self._cost_usd = 0.0
        self._window_start = time.monotonic()

    def _roll(self, now: float) -> None:
        if now - self._window_start >= self.limits.window_s:
            self._window_start = now
            self._calls = 0
            self._cost_usd = 0.0

    def check(self) -> Optional[str]:
        """Refusal reason when a ceiling is hit, else None."""
        now = time.monotonic()
        with self._lock:
            self._roll(now)
            limits = self.limits
            if limits.max_calls_per_window is not None and self._calls >= limits.max_calls_per_window:
                return (
                    f"usage limit reached: {self._calls}/{limits.max_calls_per_window} calls "
                    f"in the current {limits.window_s:.0f}s window"
                )
            if (
                limits.max_cost_usd_per_window is not None
                and self._cost_usd >= limits.max_cost_usd_per_window
            ):
                return (
                    f"usage limit reached: ${self._cost_usd:.4f}/${limits.max_cost_usd_per_window:.4f} "
                    f"in the current {limits.window_s:.0f}s window"
                )
        return None

    def record(self, cost_usd: Optional[float]) -> None:
        now = time.monotonic()
        with self._lock:
            self._roll(now)
            self._calls += 1
            if cost_usd is not None:
                self._cost_usd += cost_usd

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._roll(now)
            limits = self.limits
            warning = None
            if limits.max_calls_per_window is not None and self._calls >= limits.max_calls_per_window:
                warning = "call ceiling reached"
            if (
                warning is None
                and limits.max_cost_usd_per_window is not None
                and self._cost_usd >= limits.max_cost_usd_per_window
            ):
                warning = "cost ceiling reached"
            return {
                "configured": limits.describe(),
                "window_calls": self._calls,
                "window_cost_usd": round(self._cost_usd, 6),
                "window_remaining_s": round(
                    max(0.0, limits.window_s - (now - self._window_start)), 1
                ),
                "warning": warning,
            }


class UsageLimitExceeded(Exception):
    """Administrative ceiling hit before any provider request (FR-8.07)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
