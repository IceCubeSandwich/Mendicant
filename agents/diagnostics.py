"""Diagnostic export and health visibility (Phase 8, FR-8.05/8.06).

- `build_diagnostic_bundle`: a redacted service/configuration summary,
  error history and version information the operator can export. No raw
  evidence and no credentials by default: env vars and config values pass
  through redact_obj, and evidence content is never included.
- `health_snapshot`: database, application and MCP fixture health reported
  as distinct sections. Host metrics are optional and degrade gracefully
  when psutil is unavailable; they never influence core status.

Everything here is read-only: no diagnostic action triggers assessment
activity.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from mitsu.db.models import LLMUsageEvent, ToolExecution

from .redaction import redact_obj

_APP_START = time.monotonic()


def _version_info(build_info: dict[str, Any]) -> dict[str, Any]:
    import importlib.metadata

    version: Optional[str] = None
    for dist in ("mitsu", "mendicant"):
        try:
            version = importlib.metadata.version(dist)
            break
        except importlib.metadata.PackageNotFoundError:
            continue
    return {
        "package_version": version or "unknown (not installed as a distribution)",
        "build": build_info or {},
    }


def _config_summary(pool, mcp, policy) -> dict[str, Any]:
    profiles = []
    if pool is not None:
        for profile in pool.profiles:
            profiles.append(
                {
                    "id": profile.id,
                    "name": profile.name,
                    "provider": profile.provider,
                    "model": profile.model,
                    "base_url": profile.base_url,
                }
            )
    mcp_servers = []
    if mcp is not None:
        for status in mcp.status():
            mcp_servers.append(
                {
                    "name": status.name,
                    "state": status.state,
                    "ready": getattr(status, "ready", None),
                    "restart_count": status.restart_count,
                }
            )
    usage_limits = pool.usage_snapshot() if pool is not None and hasattr(pool, "usage_snapshot") else {}
    return {
        "llm_profiles": profiles,
        "mcp_servers": mcp_servers,
        "policy_revision": policy.revision if policy is not None else None,
        "emergency_stop": policy.stopped if policy is not None else None,
        "usage_limits": usage_limits.get("configured", {}) if usage_limits else {},
    }


def _host_metrics() -> dict[str, Any]:
    """Optional host telemetry; unavailable means 'unknown', never zero."""
    try:
        import psutil  # type: ignore
    except ImportError:
        return {"available": False}
    try:
        vm = psutil.virtual_memory()
        return {
            "available": True,
            "cpu_percent": psutil.cpu_percent(interval=None),
            "memory_percent": vm.percent,
        }
    except Exception:
        return {"available": False}


async def health_snapshot(
    *,
    session_factory: async_sessionmaker,
    pool=None,
    mcp=None,
) -> dict[str, Any]:
    """FR-8.06: distinct database / application / MCP health sections."""
    import asyncio

    # Database: real round-trip with latency.
    started = time.monotonic()
    db_ok = True
    db_error: Optional[str] = None
    try:
        async with session_factory() as session:
            await session.execute(select(func.count()).select_from(ToolExecution))
    except Exception as exc:  # health check must never raise
        db_ok = False
        db_error = f"{type(exc).__name__}: {exc}"
    db = {
        "status": "ok" if db_ok else "error",
        "latency_ms": round((time.monotonic() - started) * 1000.0, 1),
    }
    if db_error is not None:
        db["error"] = db_error

    app = {
        "status": "ok",
        "uptime_s": round(time.monotonic() - _APP_START, 1),
        "event_loop": "ok",
    }

    mcp_section: dict[str, Any]
    if mcp is not None:
        servers = [
            {
                "name": s.name,
                "state": s.state,
                "ready": getattr(s, "ready", None),
                "restarts": s.restart_count,
            }
            for s in mcp.status()
        ]
        any_unavailable = any(s["state"] != "RUNNING" for s in servers)
        mcp_section = {
            "status": "degraded" if (servers and any_unavailable) else "ok",
            "servers": servers,
            "unavailable_tools": len(mcp.unavailable_tools()),
        }
    else:
        mcp_section = {"status": "not_configured", "servers": []}

    return {
        "database": db,
        "application": app,
        "mcp": mcp_section,
        "host": _host_metrics(),
    }


async def build_diagnostic_bundle(
    *,
    session_factory: async_sessionmaker,
    pool=None,
    mcp=None,
    policy=None,
    build_info: Optional[dict[str, Any]] = None,
    error_history_limit: int = 20,
) -> dict[str, Any]:
    """FR-8.05: redacted service summary + error history + version info.

    Raw evidence rows and credential material are excluded by
    construction; every string that does appear passes through redaction.
    """
    async with session_factory() as session:
        error_rows = (
            await session.execute(
                select(LLMUsageEvent)
                .where(LLMUsageEvent.ok.is_(False))
                .order_by(LLMUsageEvent.created_at.desc())
                .limit(error_history_limit)
            )
        ).scalars().all()
        errors = [
            {
                "at": row.created_at.isoformat(timespec="seconds") if row.created_at else None,
                "profile_id": row.profile_id,
                "agent_name": row.agent_name,
                "error_class": row.error_class or "unknown",
                "correlation_id": row.correlation_id,
            }
            for row in error_rows
        ]
        taxonomy_rows = (
            await session.execute(
                select(LLMUsageEvent.error_class, func.count())
                .where(LLMUsageEvent.error_class.isnot(None))
                .group_by(LLMUsageEvent.error_class)
            )
        ).all()

    health = await health_snapshot(session_factory=session_factory, pool=pool, mcp=mcp)
    bundle = {
        "kind": "mendicant-diagnostic-bundle",
        "version": _version_info(build_info or {}),
        "health": health,
        "config": _config_summary(pool, mcp, policy),
        "error_history": errors,
        "error_taxonomy": {kind or "unknown": n for kind, n in taxonomy_rows},
        "notes": [
            "No raw evidence or credentials are included by default.",
            "cost_usd=null means the provider reported no cost estimate.",
            "error_class=usage_limit means an administrative ceiling refused the call before any request.",
        ],
    }
    return redact_obj(bundle)
