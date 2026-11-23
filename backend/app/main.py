"""API FastAPI: chat del agente + endpoints de administración/estadísticas."""
import logging
import os
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import cache, db
from .agent import answer_question
from .config import settings
from .retrieval import http, index_stats, os_client
from .schemas import ChatRequest, ChatResponse, FeedbackRequest

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("academic-agent")

FIGURES_DIR = os.path.join(settings.data_dir, "processed", "figures")
os.makedirs(FIGURES_DIR, exist_ok=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.init_db()
    yield
    await db.close_db()
    await os_client.close()
    await http.aclose()


app = FastAPI(title="Academic Agent", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.mount("/api/figures", StaticFiles(directory=FIGURES_DIR), name="figures")


def require_admin(x_admin_token: str = Header(default="")):
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail="Token de administrador inválido")


# --------------------------------------------------------------------------- chat
@app.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    session_id = req.session_id or uuid4().hex
    question = req.question.strip()
    t0 = perf_counter()

    history = await cache.get_history(session_id)
    # Solo cacheamos preguntas "independientes" (primer turno), porque las de
    # seguimiento dependen del historial.
    cached = await cache.get_answer(question) if not history else None

    if cached:
        result = {**cached, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                  "llm_requests": 0, "tool_calls": 0, "retrieval_ms": 0}
    else:
        try:
            result = await answer_question(question, history)
        except Exception as exc:
            latency = int((perf_counter() - t0) * 1000)
            log.exception("Error del agente")
            await db.save_interaction(session_id=session_id, question=question, answer="",
                                      model=settings.llm_model, latency_ms=latency, error=str(exc))
            raise HTTPException(status_code=502, detail=f"Error del agente: {exc}")

    latency = int((perf_counter() - t0) * 1000)
    interaction_id = await db.save_interaction(
        session_id=session_id, question=question, answer=result["answer"],
        model=settings.llm_model, latency_ms=latency, cache_hit=bool(cached),
        sources=result["sources"],
        **{k: result[k] for k in ("input_tokens", "output_tokens", "total_tokens",
                                  "llm_requests", "tool_calls", "retrieval_ms")},
    )
    await cache.append_history(session_id, question, result["answer"])
    if not history and not cached:
        await cache.set_answer(question, {"answer": result["answer"], "sources": result["sources"]})

    return ChatResponse(
        id=interaction_id, session_id=session_id, answer=result["answer"],
        sources=result["sources"], latency_ms=latency, retrieval_ms=result["retrieval_ms"],
        cached=bool(cached), model=settings.llm_model,
        usage={k: result[k] for k in ("input_tokens", "output_tokens", "total_tokens",
                                      "llm_requests", "tool_calls")},
    )


@app.get("/api/sessions/{session_id}/history")
async def session_history(session_id: str):
    return await cache.get_history(session_id)


@app.post("/api/interactions/{interaction_id}/feedback")
async def feedback(interaction_id: int, body: FeedbackRequest):
    if not await db.set_feedback(interaction_id, body.value):
        raise HTTPException(404, "No existe esa interacción")
    return {"ok": True}


@app.get("/api/health")
async def health():
    checks = {}

    async def check(name, coro):
        try:
            await coro
            checks[name] = "ok"
        except Exception as exc:
            checks[name] = f"error: {type(exc).__name__}"

    await check("redis", cache.r.ping())
    await check("postgres", db.fetch_one("SELECT 1"))
    await check("opensearch", os_client.info())
    await check("ollama", http.get(f"{settings.ollama_base_url}/api/tags"))
    await check("vllm_embed", http.get(f"{settings.embed_base_url}/models"))
    if settings.rerank_enabled:
        await check("vllm_rerank", http.get(f"{settings.rerank_base_url}/v1/models"))
    return {"status": "ok" if all(v == "ok" for v in checks.values()) else "degraded",
            "checks": checks}


# -------------------------------------------------------------------------- admin
@app.get("/api/admin/stats", dependencies=[Depends(require_admin)])
async def admin_stats():
    summary = await db.fetch_one("""
        SELECT count(*)                                         AS total_interactions,
               count(DISTINCT session_id)                       AS sessions,
               coalesce(round(avg(latency_ms)), 0)              AS avg_latency_ms,
               coalesce(round(avg(latency_ms) FILTER (WHERE NOT cache_hit)), 0) AS avg_latency_llm_ms,
               coalesce(round(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
                              FILTER (WHERE NOT cache_hit)), 0) AS p95_latency_ms,
               coalesce(round(avg(retrieval_ms) FILTER (WHERE NOT cache_hit)), 0) AS avg_retrieval_ms,
               coalesce(sum(input_tokens), 0)                   AS input_tokens,
               coalesce(sum(output_tokens), 0)                  AS output_tokens,
               coalesce(round(avg(input_tokens) FILTER (WHERE NOT cache_hit)), 0)  AS avg_input_tokens,
               coalesce(round(avg(output_tokens) FILTER (WHERE NOT cache_hit)), 0) AS avg_output_tokens,
               coalesce(round(avg(tool_calls) FILTER (WHERE NOT cache_hit), 2), 0)  AS avg_tool_calls,
               coalesce(round(100.0 * avg(CASE WHEN cache_hit THEN 1 ELSE 0 END), 1), 0) AS cache_hit_rate,
               count(*) FILTER (WHERE error IS NOT NULL)        AS errors,
               count(*) FILTER (WHERE feedback = 1)             AS thumbs_up,
               count(*) FILTER (WHERE feedback = -1)            AS thumbs_down
        FROM interactions
    """)
    daily = await db.fetch_all("""
        SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day,
               count(*) AS interactions,
               coalesce(round(avg(latency_ms)), 0) AS avg_latency_ms,
               coalesce(sum(input_tokens), 0) AS input_tokens,
               coalesce(sum(output_tokens), 0) AS output_tokens
        FROM interactions
        WHERE created_at > now() - interval '14 days'
        GROUP BY 1 ORDER BY 1
    """)
    return {"summary": summary, "daily": daily, "model": settings.llm_model,
            "embed_model": settings.embed_model, "rerank_enabled": settings.rerank_enabled,
            "index": await index_stats(), "redis": await cache.stats()}


@app.get("/api/admin/interactions", dependencies=[Depends(require_admin)])
async def admin_interactions(limit: int = Query(25, le=200), offset: int = 0, q: str | None = None):
    where, params = "", {"limit": limit, "offset": offset}
    if q:
        where = "WHERE question ILIKE %(q)s OR answer ILIKE %(q)s"
        params["q"] = f"%{q}%"
    rows = await db.fetch_all(f"""
        SELECT id, session_id, question, answer, model, input_tokens, output_tokens,
               total_tokens, llm_requests, tool_calls, latency_ms, retrieval_ms, cache_hit,
               sources, error, feedback, created_at
        FROM interactions {where}
        ORDER BY created_at DESC LIMIT %(limit)s OFFSET %(offset)s
    """, params)
    total = await db.fetch_one(f"SELECT count(*) AS n FROM interactions {where}",
                               {"q": params["q"]} if q else None)
    return {"total": total["n"], "items": rows}


@app.get("/api/admin/documents", dependencies=[Depends(require_admin)])
async def admin_documents():
    return await db.fetch_all("SELECT * FROM documents ORDER BY ingested_at DESC")
