"""PostgreSQL access: a read-write pool and an optional read-only pool for /dev sql."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import asyncpg
from pgvector.asyncpg import register_vector

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


async def _init_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    # vector <-> numpy array; only once the extension exists (setup.sql creates it).
    if await conn.fetchval("SELECT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'vector')"):
        await register_vector(conn)


class Database:
    def __init__(self, url: str, ro_url: str | None = None) -> None:
        self._url = url
        self._ro_url = ro_url
        self.pool: asyncpg.Pool | None = None
        self.ro_pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self.pool = await asyncpg.create_pool(self._url, min_size=1, max_size=5, init=_init_connection)
        if self._ro_url:
            self.ro_pool = await asyncpg.create_pool(self._ro_url, min_size=0, max_size=2, init=_init_connection)

    async def close(self) -> None:
        for pool in (self.pool, self.ro_pool):
            if pool is not None:
                await pool.close()

    async def apply_schema(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))

    async def ping_ms(self) -> float:
        start = time.perf_counter()
        await self.pool.fetchval("SELECT 1")
        return (time.perf_counter() - start) * 1000

    # ---------------------------------------------------------- settings

    async def get_setting(self, key: str, default: Any = None) -> Any:
        value = await self.pool.fetchval("SELECT value FROM settings WHERE key = $1", key)
        return default if value is None else value

    async def set_setting(self, key: str, value: Any) -> None:
        await self.pool.execute(
            """
            INSERT INTO settings (key, value) VALUES ($1, $2)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """,
            key,
            value,
        )

    # ------------------------------------------------------------ /dev sql

    async def readonly_query(self, sql: str, *, timeout_ms: int = 5000) -> list[asyncpg.Record]:
        """Run one statement as the read-only role inside a READ ONLY transaction."""
        if self.ro_pool is None:
            raise RuntimeError("DATABASE_RO_URL is not configured")
        async with self.ro_pool.acquire() as conn:
            async with conn.transaction(readonly=True):
                await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
                # fetch() uses a prepared statement, so only a single statement is accepted.
                return await conn.fetch(sql)
