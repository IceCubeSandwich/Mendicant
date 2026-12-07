"""Human-in-the-loop tool approval gate.

FR-4.5 (HITL Tool-Approval Gate): high-impact or destructive tool categories
intercept execution and push a structured approval card to the operator.
The worker stays in awaiting_approval until the operator approves, edits,
or rejects. Every decision is persisted in tool_approvals for the audit
trail.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from mitsu.db.models import ToolApproval

#: Tool categories that always require operator approval before execution.
HIGH_IMPACT_CATEGORIES = frozenset(
    {"exploit", "dos", "bruteforce", "credential_attack", "destructive"}
)

#: Decider: receives the pending approval record, returns True to approve.
Decider = Callable[[ToolApproval], Awaitable[bool]]


class ToolRejected(Exception):
    """Raised when the operator rejects a tool call."""

    def __init__(self, tool_name: str, approval_id: str) -> None:
        super().__init__(f"operator rejected tool {tool_name!r} (approval {approval_id})")
        self.tool_name = tool_name
        self.approval_id = approval_id


class ApprovalGate:
    """Wraps tool execution with HITL approval for high-impact categories.

    FR-7.14 approval integrity: each record binds to the exact reviewed
    arguments (args_sha256, recomputed after the operator's final edit) and
    to the policy revision in force at request time. When a PolicyCenter is
    wired, post-decision validation refuses stale revisions (scope changed,
    emergency stop, MCP config change) instead of letting the call through.
    """

    def __init__(
        self,
        decider: Decider,
        high_impact: frozenset[str] = HIGH_IMPACT_CATEGORIES,
        policy=None,
    ) -> None:
        self._decider = decider
        self._high_impact = high_impact
        self._policy = policy

    def requires_approval(self, category: Optional[str]) -> bool:
        return category in self._high_impact if category else False

    async def check(
        self,
        session: AsyncSession,
        *,
        tool_name: str,
        category: Optional[str],
        args: dict,
        intent_id: Optional[str],
        correlation_id: Optional[str] = None,
    ) -> Optional[ToolApproval]:
        """Persist the approval decision. Returns the record when required.

        Raises ToolRejected when the operator rejects. Returns None when the
        tool category does not require approval.
        """
        if not self.requires_approval(category):
            return None
        from .policy import PolicyRejection, canonical_digest

        approval = ToolApproval(
            intent_id=intent_id,
            tool_name=tool_name,
            args=args,
            status="pending",
            correlation_id=correlation_id,
        )
        # FR-7.14: snapshot the request-time args and policy revision.
        approval.args_sha256 = canonical_digest(args)
        approval.policy_revision = self._policy.revision if self._policy is not None else None
        session.add(approval)
        # NFR 5.3: commit the pending card and release the pooled connection
        # before awaiting the operator. The TUI sees the row from its own
        # connection while the worker sits in awaiting_approval.
        await session.commit()
        approved = await self._decider(approval)
        approval.status = "approved" if approved else "rejected"
        approval.decided_by = "operator"
        approval.decided_at = datetime.now(timezone.utc)
        if approved:
            # Bind to the FINAL reviewed arguments (the operator may have
            # edited them); the digest is authoritative for execution.
            approval.args_sha256 = canonical_digest(dict(approval.args))
            if self._policy is not None:
                try:
                    self._policy.assert_executable(approval_revision=approval.policy_revision)
                except PolicyRejection as exc:
                    approval.status = "rejected"
                    approval.metadata_json = {
                        **dict(approval.metadata_json or {}),
                        "invalidation_reason": str(exc),
                    }
                    await session.commit()
                    raise ToolRejected(tool_name, approval.id) from exc
        await session.commit()
        if not approved:
            raise ToolRejected(tool_name, approval.id)
        return approval


class ApprovalQueue:
    """Operator-facing approval queue (PRD 5.1, FR-4.5).

    Use as the ApprovalGate decider: high-impact tool calls park as pending
    ToolApproval rows while the worker stays in awaiting_approval. The TUI
    renders pending cards; the operator approves (optionally editing args),
    or rejects. Decisions resolve the parked worker without touching chat
    history.
    """

    def __init__(self, bus=None) -> None:
        self._waiters: dict[str, asyncio.Future] = {}
        self._pending: dict[str, ToolApproval] = {}
        self._bus = bus

    # -- decider interface -------------------------------------------------

    async def decider(self, approval: ToolApproval) -> bool:
        """ApprovalGate decider: park until the operator decides."""
        future = asyncio.get_running_loop().create_future()
        self._waiters[approval.id] = future
        self._pending[approval.id] = approval
        if self._bus is not None:
            self._bus.publish(
                "approval_requested",
                approval_id=approval.id,
                tool_name=approval.tool_name,
                args=dict(approval.args),
                intent_id=approval.intent_id,
                correlation_id=approval.correlation_id,
            )
        try:
            return await future
        finally:
            self._waiters.pop(approval.id, None)
            self._pending.pop(approval.id, None)

    # -- operator surface --------------------------------------------------

    def pending(self) -> list[ToolApproval]:
        return list(self._pending.values())

    def pending_count(self) -> int:
        return len(self._pending)

    def get(self, approval_id: str) -> Optional[ToolApproval]:
        return self._pending.get(approval_id)

    async def approve(self, approval_id: str, edited_args: Optional[dict] = None) -> bool:
        """Approve; when edited_args is given the worker executes the edit.

        FR-6.2.6: an edit leaves a field-level trail in the row's metadata
        JSONB for audit; approving without edits stores an empty trail.

        FR-9.06: a decision that races a previous one (double keypress before
        the waiter's finally-block cleanup runs) returns False instead of
        raising InvalidStateError on the finished future. First decide wins.
        """
        approval = self._pending.get(approval_id)
        future = self._waiters.get(approval_id)
        if approval is None or future is None or future.done():
            return False
        if edited_args is not None:
            trail = _edit_trail(dict(approval.args), edited_args)
            approval.metadata_json = {**dict(approval.metadata_json or {}), "edit_trail": trail}
            approval.args = edited_args  # gate commits the mutated row
        else:
            approval.metadata_json = {**dict(approval.metadata_json or {}), "edit_trail": _edit_trail(dict(approval.args), dict(approval.args))}
        self._decided(approval, approved=True)
        future.set_result(True)
        return True

    async def reject(self, approval_id: str) -> bool:
        approval = self._pending.get(approval_id)
        future = self._waiters.get(approval_id)
        if approval is None or future is None or future.done():
            return False
        self._decided(approval, approved=False)
        future.set_result(False)
        return True

    def _decided(self, approval: ToolApproval, *, approved: bool) -> None:
        if self._bus is not None:
            self._bus.publish(
                "approval_decided",
                approval_id=approval.id,
                tool_name=approval.tool_name,
                approved=approved,
                correlation_id=approval.correlation_id,
            )

    def render_card(self, approval: ToolApproval) -> str:
        args = json.dumps(approval.args, sort_keys=True)
        return f"[pending] {approval.tool_name} args={args} approval={approval.id[:8]}"


def _edit_trail(original: dict, edited: dict) -> dict:
    """Field-level changes between the requested args and the approved args."""
    trail: dict[str, dict] = {"changed": {}, "added": {}, "removed": {}}
    for name in dict.fromkeys([*original.keys(), *edited.keys()]):
        in_old, in_new = name in original, name in edited
        if in_old and in_new and original[name] != edited[name]:
            trail["changed"][name] = {"from": original[name], "to": edited[name]}
        elif in_new and not in_old:
            trail["added"][name] = {"to": edited[name]}
        elif in_old and not in_new:
            trail["removed"][name] = {"from": original[name]}
    return trail


def auto_approve(_: ToolApproval) -> Awaitable[bool]:
    """Decider for authorized lab runs: approve everything."""

    async def _decide() -> bool:
        return True

    return _decide()


def auto_reject(_: ToolApproval) -> Awaitable[bool]:
    async def _decide() -> bool:
        return False

    return _decide()
