"""PostgreSQL: conversaciones, mensajes, ejecuciones del agente y sus métricas.

Esquema normalizado (ver README, sección "Esquema de PostgreSQL"):

  documents      1 fila por paper ingerido
  conversations  1 fila por sesión de chat
  messages       turnos user/assistant de cada conversación
  agent_runs     métricas de cada respuesta (tokens, latencias por etapa, caché, error)
  run_searches   cada llamada a la herramienta buscar_en_paper dentro de una ejecución
  run_sources    fragmentos que se le dieron al LLM (página, tipo, score, rank)
"""
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id          SERIAL PRIMARY KEY,
    filename    TEXT UNIQUE NOT NULL,
    title       TEXT,
    pages       INT,
    chunks      INT,
    figures     INT,
    tables      INT,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS messages (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages (conversation_id, id);
CREATE TABLE IF NOT EXISTS agent_runs (
    id                   BIGSERIAL PRIMARY KEY,
    conversation_id      TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_message_id      BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    assistant_message_id BIGINT REFERENCES messages(id) ON DELETE CASCADE,
    model                TEXT NOT NULL,
    embed_model          TEXT,
    retrieval_mode       TEXT,
    reranked             BOOLEAN NOT NULL DEFAULT FALSE,
    answerable           BOOLEAN,
    cited_pages          INT[] NOT NULL DEFAULT '{}',
    input_tokens         INT NOT NULL DEFAULT 0,
    output_tokens        INT NOT NULL DEFAULT 0,
    llm_requests         INT NOT NULL DEFAULT 0,
    tool_calls           INT NOT NULL DEFAULT 0,
    latency_ms           INT NOT NULL,
    ttft_ms              INT,
    llm_ms               INT NOT NULL DEFAULT 0,
    retrieval_ms         INT NOT NULL DEFAULT 0,
    embed_ms             INT NOT NULL DEFAULT 0,
    search_ms            INT NOT NULL DEFAULT 0,
    rerank_ms            INT NOT NULL DEFAULT 0,
    cache_hit            BOOLEAN NOT NULL DEFAULT FALSE,
    streamed             BOOLEAN NOT NULL DEFAULT FALSE,
    error                TEXT,
    feedback             SMALLINT CHECK (feedback IN (-1, 1)),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_runs_created ON agent_runs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_conv ON agent_runs (conversation_id);
CREATE TABLE IF NOT EXISTS run_searches (
    run_id          BIGINT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    seq             INT NOT NULL,
    query           TEXT NOT NULL,
    embed_cache_hit BOOLEAN NOT NULL DEFAULT FALSE,
    embed_ms        INT NOT NULL DEFAULT 0,
    search_ms       INT NOT NULL DEFAULT 0,
    rerank_ms       INT NOT NULL DEFAULT 0,
    hits            INT NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS run_sources (
    run_id     BIGINT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    rank       INT NOT NULL,
    chunk_id   TEXT NOT NULL,
    page       INT,
    chunk_type TEXT,
    headings   TEXT,
    score      REAL,
    PRIMARY KEY (run_id, rank)
);
CREATE OR REPLACE VIEW v_interactions AS
SELECT r.*, um.content AS question, coalesce(am.content, '') AS answer
FROM agent_runs r
JOIN messages um ON um.id = r.user_message_id
LEFT JOIN messages am ON am.id = r.assistant_message_id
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


async def save_run(conversation_id: str, question: str, answer: str | None, run: dict,
                   sources: list[dict], traces: list[dict]) -> int:
    """Guarda en una transacción: conversación, mensajes, ejecución, búsquedas y fuentes."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO conversations (id, title) VALUES (%s, %s)
               ON CONFLICT (id) DO UPDATE SET updated_at = now()""",
            (conversation_id, question[:120]),
        )
        cur = await conn.execute(
            "INSERT INTO messages (conversation_id, role, content) VALUES (%s, 'user', %s) RETURNING id",
            (conversation_id, question),
        )
        user_mid = (await cur.fetchone())["id"]
        asst_mid = None
        if answer is not None:
            cur = await conn.execute(
                "INSERT INTO messages (conversation_id, role, content) VALUES (%s, 'assistant', %s) RETURNING id",
                (conversation_id, answer),
            )
            asst_mid = (await cur.fetchone())["id"]
        row = {"conversation_id": conversation_id, "user_message_id": user_mid,
               "assistant_message_id": asst_mid, **run}
        cols = ", ".join(row)
        vals = ", ".join(f"%({k})s" for k in row)
        cur = await conn.execute(f"INSERT INTO agent_runs ({cols}) VALUES ({vals}) RETURNING id", row)
        run_id = (await cur.fetchone())["id"]
        for i, t in enumerate(traces):
            await conn.execute(
                """INSERT INTO run_searches (run_id, seq, query, embed_cache_hit, embed_ms, search_ms, rerank_ms, hits)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (run_id, i, t["query"], t.get("embed_cache_hit", False), t.get("embed_ms", 0),
                 t.get("search_ms", 0), t.get("rerank_ms", 0), t.get("hits", 0)),
            )
        for i, s in enumerate(sources):
            await conn.execute(
                """INSERT INTO run_sources (run_id, rank, chunk_id, page, chunk_type, headings, score)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (run_id, i, s["chunk_id"], s.get("page"), s.get("type"), s.get("headings"), s.get("score")),
            )
        return run_id


async def conversation_messages(conversation_id: str) -> list[dict]:
    return await fetch_all(
        """SELECT m.id, m.role, m.content, m.created_at, r.id AS run_id, r.cited_pages,
                  r.answerable, r.latency_ms, r.input_tokens, r.output_tokens, r.cache_hit
           FROM messages m
           LEFT JOIN agent_runs r ON r.assistant_message_id = m.id
           WHERE m.conversation_id = %s ORDER BY m.id""",
        (conversation_id,),
    )


async def history_pairs(conversation_id: str, limit: int) -> list[dict]:
    """Últimos turnos (pregunta, respuesta) de la conversación, para dar contexto al LLM."""
    rows = await fetch_all(
        """SELECT question AS q, answer AS a FROM v_interactions
           WHERE conversation_id = %s AND error IS NULL ORDER BY id DESC LIMIT %s""",
        (conversation_id, limit),
    )
    return list(reversed(rows))


async def set_feedback(run_id: int, value: int) -> bool:
    async with pool.connection() as conn:
        cur = await conn.execute("UPDATE agent_runs SET feedback = %s WHERE id = %s", (value, run_id))
        return cur.rowcount > 0


async def fetch_all(sql: str, params=None) -> list[dict]:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def fetch_one(sql: str, params=None) -> dict | None:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchone()
