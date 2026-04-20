"""
Async PostgreSQL helpers for chat history and NWS response caching.

Uses asyncpg with a connection pool. Tables are created automatically
on first call to ``init_db()``.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

log = logging.getLogger("mcp-db")

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://localhost:5432/mcpex",
)

CACHE_TTL = timedelta(minutes=15)

_pool: asyncpg.Pool | None = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_history (
    id          SERIAL PRIMARY KEY,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    tools_used  JSONB,
    created_at  TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS weather_cache (
    id          SERIAL PRIMARY KEY,
    url         TEXT UNIQUE NOT NULL,
    response    JSONB NOT NULL,
    fetched_at  TIMESTAMPTZ DEFAULT now()
);
"""


async def init_db(dsn: str | None = None) -> None:
    """Create the connection pool and ensure tables exist."""
    global _pool
    if _pool is not None:
        return
    dsn = dsn or DATABASE_URL
    try:
        _pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
        async with _pool.acquire() as conn:
            await conn.execute(_SCHEMA)
        log.info("Database initialised (%s)", dsn.split("@")[-1] if "@" in dsn else dsn)
    except Exception as exc:
        log.warning("Database unavailable — running without persistence: %s", exc)
        _pool = None


async def close_db() -> None:
    """Gracefully close the connection pool."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


# ------------------------------------------------------------------
# Chat history
# ------------------------------------------------------------------

async def save_message(
    session_id: str,
    role: str,
    content: str,
    tools_used: list[dict[str, Any]] | None = None,
) -> None:
    """Insert a single chat message into history."""
    if _pool is None:
        return
    try:
        async with _pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO chat_history (session_id, role, content, tools_used)
                VALUES ($1, $2, $3, $4)
                """,
                session_id,
                role,
                content,
                json.dumps(tools_used) if tools_used else None,
            )
    except Exception as exc:
        log.warning("Failed to save message: %s", exc)


# ------------------------------------------------------------------
# Weather cache
# ------------------------------------------------------------------

async def get_cached(url: str) -> dict[str, Any] | None:
    """Return a cached NWS response if it exists and is fresh, else None."""
    if _pool is None:
        return None
    try:
        async with _pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT response, fetched_at FROM weather_cache WHERE url = $1",
                url,
            )
        if row is None:
            return None
        age = datetime.now(timezone.utc) - row["fetched_at"]
        if age > CACHE_TTL:
            log.debug("Cache stale for %s (age %s)", url, age)
            return None
        log.debug("Cache hit for %s", url)
        return json.loads(row["response"])
    except Exception as exc:
        log.warning("Cache read error: %s", exc)
        return None


async def set_cached(url: str, response: dict[str, Any]) -> None:
    """Upsert a cached NWS response."""
    if _pool is None:
        return
    try:
        async with _pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO weather_cache (url, response, fetched_at)
                VALUES ($1, $2::jsonb, now())
                ON CONFLICT (url)
                DO UPDATE SET response = EXCLUDED.response, fetched_at = now()
                """,
                url,
                json.dumps(response),
            )
    except Exception as exc:
        log.warning("Cache write error: %s", exc)
