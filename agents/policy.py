"""Deterministic policy center (Phase 7.2, FR-7.13/7.14/7.20/7.21).

One code-level object holds everything a tool call is checked against:

- the engagement scope (target authorization, FR-7.13)
- a monotonically increasing policy revision (FR-7.14)
- the emergency-stop flag (FR-7.20)
- the approved MCP server configuration digest (FR-7.21)

Policy checks run synchronously in Python, outside the model: model output,
imported text, untrusted MCP responses and raw JSON approval edits all flow
through the same deterministic functions and none of them can mutate this
object. Scope steering goes through SteeringEngine, which bumps the revision
so outstanding approvals taken under the old rules go stale.
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Optional

from .scope import EngagementScope


def canonical_digest(value: Any) -> str:
    """Stable sha256 over a JSON value (sorted keys, compact separators).

    Used to bind approvals to the exact reviewed arguments and verification
    records to the exact reviewed claim (FR-7.14, FR-7.09).
    """
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PolicyCenter:
    """Mutable-by-code-only policy state with a revision counter.

    The revision increments on every material policy change (scope swap,
    emergency stop, MCP config change). Approvals record the revision in
    force at request time; execution refuses stale revisions.
    """

    def __init__(self, scope: Optional[EngagementScope] = None) -> None:
        self._lock = threading.Lock()
        self._scope = scope or EngagementScope()
        self._revision = 0
        self._stopped = False
        #: sha256 of the approved MCP server configuration list (FR-7.21).
        self._mcp_config_digest: Optional[str] = None
        self.audit_log: list[dict[str, Any]] = []  # in-memory; persisted rows use correlation ids

    # -- state ---------------------------------------------------------------

    @property
    def scope(self) -> EngagementScope:
        return self._scope

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def mcp_config_digest(self) -> Optional[str]:
        return self._mcp_config_digest

    def _record(self, kind: str, **detail: Any) -> None:
        from datetime import datetime, timezone

        self.audit_log.append(
            {"kind": kind, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "detail": detail}
        )

    # -- mutations (bump the revision) ------------------------------------------

    def replace_scope(self, scope: EngagementScope) -> None:
        """Swap the authorized scope. Callers hold the steering lock.

        Mutates the shared EngagementScope in place (EngagementScope.replace)
        so workers holding a reference to the original instance observe the
        new rules on their next check; the object identity never changes.
        """
        with self._lock:
            self._scope.replace(
                allowed_networks=list(scope.allowed_networks),
                allowed_domains=list(scope.allowed_domains),
                denied_targets=list(scope.denied_targets),
            )
            self._revision += 1
        self._record("scope_replaced", revision=self._revision)

    def emergency_stop(self, actor: str = "operator") -> None:
        """FR-7.20: prevent new external actions. Idempotent."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self._revision += 1
        self._record("emergency_stop", actor=actor, revision=self._revision)

    def clear_stop(self, actor: str = "operator") -> None:
        """Lift the emergency stop (new work may start; interrupted work is
        still never replayed automatically, FR-7.22)."""
        with self._lock:
            if not self._stopped:
                return
            self._stopped = False
            self._revision += 1
        self._record("stop_cleared", actor=actor, revision=self._revision)

    def approve_mcp_config(self, configs: list[Any]) -> None:
        """FR-7.21: record the reviewed server configuration digest.

        `configs` is the list of MCPServerConfig-shaped dicts the maintainer
        approved; any later reload with different content changes the digest,
        which operators can diff in the audit log.
        """
        digest = canonical_digest(
            [
                {"name": c.name, "command": c.command, "args": c.args, "env": c.env, "tools": c.tools}
                for c in configs
            ]
        )
        with self._lock:
            self._mcp_config_digest = digest
            self._revision += 1
        self._record("mcp_config_approved", digest=digest[:16], revision=self._revision)

    # -- checks ------------------------------------------------------------------

    def assert_executable(self, *, approval_revision: Optional[int]) -> None:
        """Raise when the call may not proceed under current policy.

        - emergency stop: no new external actions at all (FR-7.20)
        - stale approval revision: the policy changed since the operator
          reviewed the card; the approval is void (FR-7.14)
        """
        if self._stopped:
            raise PolicyRejection("emergency stop is in effect; no new external actions")
        if approval_revision is not None and approval_revision != self._revision:
            raise StaleApproval(
                f"approval was taken under policy revision {approval_revision}, "
                f"current revision is {self._revision}; re-approval required"
            )


class PolicyRejection(Exception):
    """A deterministic policy check refused the action (FR-7.13)."""


class StaleApproval(PolicyRejection):
    """The approval no longer matches current policy (FR-7.14)."""
