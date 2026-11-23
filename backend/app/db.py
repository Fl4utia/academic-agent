"""PostgreSQL: guarda cada pregunta/respuesta con sus métricas."""
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS interactions (
    id            BIGSERIAL PRIMARY KEY,
    session_id    TEXT NOT NULL,
    question      TEXT NOT NULL,
    answer        TEXT NOT NULL,
    model         TEXT,
    input_tokens  INT DEFAULT 0,
    output_tokens INT DEFAULT 0,
    total_tokens  INT DEFAULT 0,
    llm_requests  INT DEFAULT 0,
    tool_calls    INT DEFAULT 0,
    latency_ms    INT NOT NULL,
    retrieval_ms  INT DEFAULT 0,
    cache_hit     BOOLEAN DEFAULT FALSE,
    sources       JSONB DEFAULT '[]'::jsonb,
    error         TEXT,
    feedback      SMALLINT,
    created_at    TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_interactions_created ON interactions (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_interactions_session ON interactions (session_id);
CREATE TABLE IF NOT EXISTS documents (
    id          SERIAL PRIMARY KEY,
    filename    TEXT UNIQUE NOT NULL,
    title       TEXT,
    pages       INT,
    chunks      INT,
    figures     INT,
    tables      INT,
    ingested_at TIMESTAMPTZ DEFAULT now()
)
"""

pool: AsyncConnectionPool | None = None


async def init_db() -> None:
    global pool
    pool = AsyncConnectionPool(
        settings.postgres_dsn, min_size=1, max_size=10, open=False,
        kwargs={"row_factory": dict_row},
    )
    await pool.open()
    async with pool.connection() as conn:
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                await conn.execute(stmt)


async def close_db() -> None:
    if pool:
        await pool.close()


async def save_interaction(**row) -> int:
    row = {**row, "sources": Jsonb(row.get("sources", []))}
    cols = ", ".join(row.keys())
    vals = ", ".join(f"%({k})s" for k in row.keys())
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"INSERT INTO interactions ({cols}) VALUES ({vals}) RETURNING id", row
        )
        return (await cur.fetchone())["id"]


async def set_feedback(interaction_id: int, value: int) -> bool:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "UPDATE interactions SET feedback = %s WHERE id = %s", (value, interaction_id)
        )
        return cur.rowcount > 0


async def fetch_all(sql: str, params=None) -> list[dict]:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def fetch_one(sql: str, params=None) -> dict | None:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchone()
