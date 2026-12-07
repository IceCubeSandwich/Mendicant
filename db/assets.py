"""Asset Graph write helpers: idempotent node/edge upserts.

PostgreSQL-specific INSERT ... ON CONFLICT keeps worker discoveries
deduplicated under concurrent writes, and JSONB metadata merges instead of
overwriting existing keys.
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ASSET_NODE_TYPES, AssetEdge, AssetNode


async def upsert_node(
    session: AsyncSession,
    node_type: str,
    value: str,
    *,
    metadata: Optional[dict[str, Any]] = None,
    source_intent_id: Optional[str] = None,
) -> AssetNode:
    if node_type not in ASSET_NODE_TYPES:
        raise ValueError(f"unknown asset node type: {node_type!r}")
    metadata = metadata or {}
    stmt = pg_insert(AssetNode).values(
        node_type=node_type, value=value, metadata=metadata, source_intent_id=source_intent_id
    )
    node_meta = AssetNode.__table__.c.metadata
    stmt = stmt.on_conflict_do_update(
        index_elements=["node_type", "value"],
        set_={
            # Merge JSONB keys so concurrent discoveries enrich, not clobber.
            "metadata": node_meta.op("||")(stmt.excluded.metadata),
            "source_intent_id": stmt.excluded.source_intent_id,
        },
    ).returning(AssetNode.id)
    node_id = (await session.execute(stmt)).scalar_one()
    # Re-read: RETURNING on CONFLICT DO UPDATE does not reflect merged JSONB
    # in ORM-loaded objects, and populate_existing guards against the identity
    # map returning a stale instance when the session already saw this node.
    node = (
        await session.execute(
            select(AssetNode).where(AssetNode.id == node_id),
            execution_options={"populate_existing": True},
        )
    ).scalar_one()
    # FR-7.23: no internal commit. The caller owns the transaction boundary
    # so a payload persist is all-or-nothing (worker._persist_payload).
    return node


async def upsert_edge(
    session: AsyncSession,
    src_id: str,
    dst_id: str,
    edge_type: str,
    *,
    metadata: Optional[dict[str, Any]] = None,
) -> AssetEdge:
    metadata = metadata or {}
    stmt = pg_insert(AssetEdge).values(src_id=src_id, dst_id=dst_id, edge_type=edge_type, metadata=metadata)
    edge_meta = AssetEdge.__table__.c.metadata
    stmt = stmt.on_conflict_do_update(
        index_elements=["src_id", "dst_id", "edge_type"],
        set_={"metadata": edge_meta.op("||")(stmt.excluded.metadata)},
    ).returning(AssetEdge.id)
    edge_id = (await session.execute(stmt)).scalar_one()
    edge = (
        await session.execute(
            select(AssetEdge).where(AssetEdge.id == edge_id),
            execution_options={"populate_existing": True},
        )
    ).scalar_one()
    # FR-7.23: no internal commit; the caller owns the transaction boundary.
    return edge
