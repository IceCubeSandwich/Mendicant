"""In-memory event bus for TUI deltas (NFR 5.3).

Dashboard widgets subscribe to typed events instead of polling PostgreSQL on
every keystroke; heavy aggregates still come from throttled DB queries. The
bus is process-local and deliberately tiny: no persistence, no replay.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class Event:
    """A bus event. `kind` names the payload shape (see KIND_* constants)."""

    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


#: Event kinds
KIND_WORKER_STARTED = "worker_started"
KIND_WORKER_STOPPED = "worker_stopped"
KIND_APPROVAL_REQUESTED = "approval_requested"
KIND_APPROVAL_DECIDED = "approval_decided"
KIND_AGENT_STATE = "agent_state"


Subscriber = Callable[[Event], None]


class EventBus:
    """Fan-out pub/sub. Subscribers are sync callables; they must not block."""

    def __init__(self) -> None:
        self._subscribers: list[Subscriber] = []
        self._queue_subscribers: list[asyncio.Queue[Event]] = []
        self.published: list[Event] = []  # test/diagnostics ring (unbounded, small)

    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return unsubscribe

    def queue(self, maxsize: int = 256) -> "EventSubscription":
        return EventSubscription(self, maxsize)

    def publish(self, kind: str, **payload: Any) -> Event:
        event = Event(kind=kind, payload=payload)
        self.published.append(event)
        for callback in list(self._subscribers):
            try:
                callback(event)
            except Exception:  # a bad subscriber must never break the bus
                pass
        for q in list(self._queue_subscribers):
            if not q.full():
                q.put_nowait(event)
        return event


class EventSubscription:
    """Async-queue view of the bus: `async for event in sub.stream()`."""

    def __init__(self, bus: EventBus, maxsize: int) -> None:
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        bus._queue_subscribers.append(self._queue)
        self._bus = bus

    def close(self) -> None:
        if self._queue in self._bus._queue_subscribers:
            self._bus._queue_subscribers.remove(self._queue)

    async def stream(self) -> AsyncIterator[Event]:
        while True:
            yield await self._queue.get()
