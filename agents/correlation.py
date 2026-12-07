"""Correlation IDs (FR-8.01): one id per unit of work, end to end.

A correlation id ties together everything one operator-authorized action
touches: the intent row, bus events, the approval request and decision,
tool executions, persisted evidence and LLM usage rows. The id travels in a
context variable so transport signatures stay unchanged: whatever task is
processing the intent sets the context, and the pool's usage events pick
it up at emit time in the same task context.

Model output can read the id (it is not a secret) but cannot mint one:
only code paths that create intents or administrative events call
`new_correlation_id`.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from typing import Optional

_current: ContextVar[Optional[str]] = ContextVar("mendicant_correlation_id", default=None)


def new_correlation_id() -> str:
    """Mint a fresh correlation id (code paths only)."""
    return str(uuid.uuid4())


def get_correlation_id() -> Optional[str]:
    """Correlation id of the work the current task is processing, if any."""
    return _current.get()


class correlation_context:
    """Set the correlation id for the enclosed async work.

    Usage::

        with correlation_context(intent.correlation_id or new_correlation_id()):
            await worker._process(session, intent)
    """

    def __init__(self, correlation_id: Optional[str]) -> None:
        self._value = correlation_id
        self._token: Optional[Token] = None

    def __enter__(self) -> "correlation_context":
        self._token = _current.set(self._value)
        return self

    def __exit__(self, *exc_info) -> None:
        if self._token is not None:
            _current.reset(self._token)
            self._token = None
