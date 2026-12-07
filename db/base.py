"""Async engine and session factory for the Mendicant PostgreSQL layer.

NFR (Part 5.3): bounded asyncpg pools, pool_min_size=4, pool_max_size=20.
The database URL comes from MENDICANT_DATABASE_URL, falling back to
MITSU_DATABASE_URL for fork compatibility, then to a local default.
"""

from __future__ import annotations

import os
from typing import Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .models import Base

DEFAULT_POOL_MIN = 4
DEFAULT_POOL_MAX = 20
DEFAULT_URL = "postgresql+asyncpg://mendicant:mendicant@localhost:5432/mendicant"


def database_url() -> str:
    return (
        os.environ.get("MENDICANT_DATABASE_URL")
        or os.environ.get("MITSU_DATABASE_URL")
        or DEFAULT_URL
    )


def make_engine(
    url: Optional[str] = None,
    pool_min_size: int = DEFAULT_POOL_MIN,
    pool_max_size: int = DEFAULT_POOL_MAX,
) -> AsyncEngine:
    if pool_max_size < pool_min_size:
        raise ValueError("pool_max_size must be >= pool_min_size")
    return create_async_engine(
        url or database_url(),
        pool_size=pool_min_size,
        max_overflow=pool_max_size - pool_min_size,
        pool_pre_ping=True,
    )


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    """Create Phase 1 tables. Alembic owns migrations; this is for tests/dev."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
