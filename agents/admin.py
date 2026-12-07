"""Administrative CLI operations (Phase 9, FR-9.05).

Read-only status, configuration validation, diagnostic export and
migration checks. Nothing here starts the fleet, spawns MCP servers,
replays recovery, or performs any assessment action: the only database
access is SELECT-shaped (counts, alembic_version), and every function is
safe to run while the console is offline.

Design notes:
- Status renders database/application/host sections plus storage counts
  and interrupted-work tallies (surfaced, never modified).
- Config validation reuses ConfigManager.validate against a candidate
  document from a file; it never persists or binds.
- Diagnostic export reuses the FR-8.05 redacted bundle builder.
- Migration checks compare alembic script heads with the alembic_version
  rows actually applied in the target database.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import func, select, text

from mitsu.db.base import make_engine, session_factory as make_session_factory
from mitsu.db.models import Engagement, Evidence, Finding, Intent, ToolExecution

from .config import ConfigManager
from .diagnostics import build_diagnostic_bundle, health_snapshot
from .redaction import redact_url


async def admin_status(database_url: str) -> dict[str, Any]:
    """Read-only operator status. Never mutates rows, never raises."""
    engine = make_engine(database_url, pool_min_size=1, pool_max_size=2)
    try:
        sf = make_session_factory(engine)
        health = await health_snapshot(session_factory=sf, pool=None, mcp=None)
        async with sf() as session:
            counts = {}
            for model, label in (
                (Engagement, "engagements"),
                (Intent, "intents"),
                (Finding, "findings"),
                (Evidence, "evidence"),
                (ToolExecution, "tool_executions"),
            ):
                try:
                    counts[label] = (
                        await session.execute(select(func.count()).select_from(model))
                    ).scalar_one()
                except Exception as exc:  # status must never raise
                    counts[label] = f"error: {type(exc).__name__}"
            try:
                intent_statuses = (
                    await session.execute(
                        select(Intent.status, func.count()).group_by(Intent.status)
                    )
                ).all()
            except Exception as exc:  # status must never raise
                intent_statuses = [("error", f"{type(exc).__name__}: {exc}")]
            try:
                applied = (
                    await session.execute(text("SELECT version_num FROM alembic_version"))
                ).scalars().all()
            except Exception:
                applied = []
        return {
            "database_url": redact_url(database_url),
            "health": health,
            "counts": counts,
            "intents_by_status": {status: n for status, n in intent_statuses},
            "migrations_applied": sorted(applied),
            "read_only": True,
        }
    finally:
        await engine.dispose()


def validate_config_file(path: Path) -> dict[str, Any]:
    """Validate a candidate config document without persisting or binding."""
    manager = ConfigManager()
    try:
        candidate = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "issues": [f"{path}: unreadable or invalid JSON: {exc}"]}
    issues = manager.validate(candidate)
    return {
        "ok": not issues,
        "issues": [issue.render() for issue in issues],
        "preview": manager.preview(candidate) if isinstance(candidate, dict) else "",
        "read_only": True,
    }


async def export_diagnostics(
    database_url: str,
    *,
    build_info: Optional[dict[str, Any]] = None,
    error_history_limit: int = 20,
) -> dict[str, Any]:
    """Redacted diagnostic bundle (FR-8.05) for external support."""
    engine = make_engine(database_url, pool_min_size=1, pool_max_size=2)
    try:
        sf = make_session_factory(engine)
        return await build_diagnostic_bundle(
            session_factory=sf,
            pool=None,
            mcp=None,
            policy=None,
            build_info=build_info or {"source": "admin-cli"},
            error_history_limit=error_history_limit,
        )
    finally:
        await engine.dispose()


async def check_migrations(database_url: str) -> dict[str, Any]:
    """Compare alembic script heads with versions applied in the database."""
    from alembic.config import Config as AlembicConfig
    from alembic.script import ScriptDirectory

    repo_root = Path(__file__).resolve().parents[1]
    alembic_config = AlembicConfig(str(repo_root / "alembic.ini"))
    # The ini uses a relative script_location; anchor it to the repo so
    # checks work from any CWD (operators run the CLI from anywhere).
    alembic_config.set_main_option("script_location", str(repo_root / "alembic"))
    script = ScriptDirectory.from_config(alembic_config)
    heads = sorted(script.get_heads())
    known = {revision.revision for revision in script.walk_revisions()}

    engine = make_engine(database_url, pool_min_size=1, pool_max_size=2)
    applied: list[str] = []
    db_error: Optional[str] = None
    try:
        try:
            async with engine.connect() as conn:
                applied = sorted(
                    (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all()
                )
        except Exception as exc:  # migration check must never raise
            db_error = f"{type(exc).__name__}: {exc}"
    finally:
        await engine.dispose()

    unknown_applied = sorted(set(applied) - known)
    head_set = set(heads)
    pending = sorted(head_set - set(applied))
    ok = not db_error and not unknown_applied and not pending and len(applied) > 0
    return {
        "ok": ok,
        "heads": heads,
        "applied": applied,
        "pending": pending,
        "unknown_applied": unknown_applied,
        "database_error": db_error,
        "read_only": True,
    }


def render_migrations(report: dict[str, Any]) -> str:
    lines = ["Migration checks (read-only):"]
    lines.append(f"  script heads: {', '.join(report['heads']) or '(none)'}")
    lines.append(f"  applied: {', '.join(report['applied']) or '(none)'}")
    if report["database_error"]:
        lines.append(f"  database error: {report['database_error']}")
    if report["pending"]:
        lines.append(f"  pending: {', '.join(report['pending'])}")
    if report["unknown_applied"]:
        lines.append(
            f"  unknown applied (not in scripts): {', '.join(report['unknown_applied'])}"
        )
    if report["ok"]:
        lines.append("  status: ok (schema fully migrated)")
    else:
        lines.append("  status: attention required")
    return "\n".join(lines)


def render_status(status: dict[str, Any]) -> str:
    lines = [f"Status (db: {status['database_url']}):"]
    health = status["health"]
    db = health.get("database", {})
    lines.append(f"  database: {db.get('status')} latency_ms={db.get('latency_ms')}")
    lines.append(f"  application: {health.get('application', {}).get('status')}")
    host = health.get("host", {})
    if host:
        lines.append(
            "  host: "
            + " ".join(f"{key}={value}" for key, value in sorted(host.items()))
        )
    lines.append("  storage counts:")
    for key, value in sorted(status["counts"].items()):
        lines.append(f"    {key}: {value}")
    lines.append("  intents by status:")
    for key, value in sorted(status["intents_by_status"].items()):
        lines.append(f"    {key}: {value}")
    if not status["intents_by_status"]:
        lines.append("    (none)")
    lines.append(f"  migrations applied: {', '.join(status['migrations_applied']) or '(none)'}")
    lines.append("  mode: read-only (no assessment actions started)")
    return "\n".join(lines)
