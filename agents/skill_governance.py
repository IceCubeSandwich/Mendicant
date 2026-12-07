"""Skills governance records (FR-9.08).

Documents version, origin, trust classification and allowed permissions
for installed skills, and diffs the documented state against the live
catalog so an operator can review changes without executing anything.

Everything here is bookkeeping: no skill, tool or MCP server is ever
invoked from this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import select

#: Governance fields compared by review_changes, in report order.
_GOVERNED_FIELDS: tuple[str, ...] = ("version", "origin", "trust", "permissions")


@dataclass
class GovernanceChange:
    """One difference between the documented state and the live catalog."""

    kind: str  # "added" | "removed" | "changed"
    name: str
    field: str = ""
    old: str = ""
    new: str = ""

    def render(self) -> str:
        if self.kind == "changed":
            return f"changed {self.name} {self.field}: {self.old} -> {self.new}"
        return f"{self.kind} {self.name}"


def _entry_state(entry) -> dict[str, Any]:
    return {
        "version": entry.version,
        "origin": entry.origin,
        "trust": entry.trust,
        "permissions": list(entry.permissions),
    }


def _record_state(record) -> dict[str, Any]:
    return {
        "version": record.version,
        "origin": record.origin,
        "trust": record.trust,
        "permissions": list(record.permissions or []),
    }


async def document_catalog(catalog, *, source: str, session_factory) -> int:
    """Upsert one governance row per installed catalog entry.

    Re-documenting the same state is a no-op for content; updated_at
    touches only rows whose governed fields actually changed. Rows for
    skills that have since been removed from the catalog are kept, not
    pruned: /mcp reload auto-documents after every reload, and pruning
    would erase the "removed" signal before the operator can review it.
    Such rows stay visible in /skills review as removals until they are
    reconciled out of band. Returns the number of installed entries
    documented.
    """
    from mitsu.db.models import SkillGovernance

    installed = catalog.installed()
    async with session_factory() as session:
        result = await session.execute(select(SkillGovernance))
        rows = {row.name: row for row in result.scalars()}
        for entry in installed:
            state = _entry_state(entry)
            row = rows.get(entry.name)
            if row is None:
                session.add(
                    SkillGovernance(
                        name=entry.name,
                        version=state["version"],
                        origin=state["origin"],
                        trust=state["trust"],
                        permissions=state["permissions"],
                        source=source,
                    )
                )
            elif _record_state(row) != state:
                row.version = state["version"]
                row.origin = state["origin"]
                row.trust = state["trust"]
                row.permissions = state["permissions"]
                row.source = source
        await session.commit()
    return len(installed)


async def documented_records(session_factory) -> dict[str, Any]:
    """Current documented state by skill name (empty when never documented)."""
    from mitsu.db.models import SkillGovernance

    async with session_factory() as session:
        result = await session.execute(select(SkillGovernance))
        return {row.name: row for row in result.scalars()}


async def review_changes(catalog, *, session_factory) -> list[GovernanceChange]:
    """Diff the documented governance rows against the live catalog.

    Read-only: never mutates the database and never executes a skill or
    tool. Reports entries present only in the catalog ("added"), present
    only in the documented state ("removed"), and per-field differences
    in the governed fields ("changed").
    """
    rows = await documented_records(session_factory)
    changes: list[GovernanceChange] = []
    live = {entry.name: entry for entry in catalog.installed()}

    for name in sorted(live):
        entry = live[name]
        row = rows.get(name)
        if row is None:
            changes.append(GovernanceChange(kind="added", name=name))
            continue
        documented = _record_state(row)
        current = _entry_state(entry)
        for field in _GOVERNED_FIELDS:
            if documented[field] != current[field]:
                changes.append(
                    GovernanceChange(
                        kind="changed",
                        name=name,
                        field=field,
                        old=_render_value(documented[field]),
                        new=_render_value(current[field]),
                    )
                )
    for name in sorted(set(rows) - set(live)):
        changes.append(GovernanceChange(kind="removed", name=name))
    return changes


def _render_value(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(str(v) for v in value) + "]"
    return str(value)


def render_governance_table(rows: dict[str, Any]) -> str:
    """Human-readable /skills listing, sorted by skill name."""
    if not rows:
        return "no skills documented yet (run /skills document)"
    lines = []
    for name in sorted(rows):
        record = rows[name]
        perms = ", ".join(record.permissions or []) or "-"
        lines.append(
            f"{name} version={record.version or '-'} origin={record.origin or '-'} "
            f"trust={record.trust or '-'} permissions=[{perms}]"
        )
    return "\n".join(lines)


def render_changes(changes: list[GovernanceChange]) -> str:
    if not changes:
        return "no governance changes"
    return "\n".join(change.render() for change in changes)
