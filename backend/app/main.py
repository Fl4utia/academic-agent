"""API FastAPI: chat del agente (normal y streaming SSE) + endpoints de administración."""
import json
import logging
import os
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded

from . import cache, db
from .agent import answer_question, stream_answer
from .config import settings
from .retrieval import RetrievalError, http, index_stats, os_client, search
from .schemas import ChatRequest, ChatResponse, FeedbackRequest, SearchRequest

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


def friendly_error(exc: Exception) -> str:
    """Traduce excepciones a un mensaje entendible para la UI."""
    if isinstance(exc, RetrievalError):
        return f"No se pudo consultar OpenSearch/embeddings: {exc}"
    if isinstance(exc, (httpx.ConnectError, ConnectionError)) or "Connection" in type(exc).__name__:
        return f"No hay conexión con el servidor del LLM (Ollama en {settings.ollama_base_url})."
    if isinstance(exc, ModelHTTPError):
        return f"El servidor del LLM respondió con error {exc.status_code}: {exc.body}"
    if isinstance(exc, UsageLimitExceeded):
        return "El agente excedió el límite de llamadas al modelo para esta pregunta."
    if isinstance(exc, UnexpectedModelBehavior):
        return f"El modelo no produjo una respuesta válida: {exc}"
    return f"{type(exc).__name__}: {exc}"


# --------------------------------------------------------------------------- chat
async def _load_history(session_id: str) -> list[dict]:
    history = await cache.get_history(session_id)
    if history is None:  # Redis vacío/expirado: Postgres es la fuente de verdad
        history = await db.history_pairs(session_id, settings.history_turns)
        if history:
            await cache.set_history(session_id, history)
    return history


def _run_row(result: dict, latency_ms: int, cached: bool, streamed: bool) -> dict:
    keys = ("input_tokens", "output_tokens", "llm_requests", "tool_calls", "retrieval_ms",
            "embed_ms", "search_ms", "rerank_ms", "llm_ms", "ttft_ms")
    row = {k: result.get(k, 0) for k in keys}
    if cached:
        row = {k: 0 for k in keys} | {"ttft_ms": latency_ms}
    traces = result.get("traces") or []
    return row | {
        "model": settings.llm_model, "embed_model": settings.embed_model,
        "retrieval_mode": settings.retrieval_mode,
        "reranked": any(t.get("reranked") for t in traces) and not cached,
        "answerable": result.get("answerable"), "cited_pages": result.get("cited_pages") or [],
        "latency_ms": latency_ms, "cache_hit": cached, "streamed": streamed,
    }


async def _persist(session_id: str, question: str, history: list[dict], result: dict,
                   latency_ms: int, cached: bool, streamed: bool) -> ChatResponse:
    run = _run_row(result, latency_ms, cached, streamed)
    run_id = await db.save_run(session_id, question, result["answer"], run,
                               result["sources"], [] if cached else result.get("traces", []))
    await cache.append_history(session_id, question, result["answer"])
    if not history and not cached:
        await cache.set_answer(question, {k: result[k] for k in ("answer", "answerable", "cited_pages",
                                                                  "sources", "searches")})
    return ChatResponse(
        id=run_id, session_id=session_id, answer=result["answer"],
        answerable=bool(result.get("answerable", True)), cited_pages=result.get("cited_pages") or [],
        searches=result.get("searches") or [], sources=result["sources"],
        latency_ms=latency_ms, retrieval_ms=run["retrieval_ms"], cached=cached, model=settings.llm_model,
        usage={"input_tokens": run["input_tokens"], "output_tokens": run["output_tokens"],
               "total_tokens": run["input_tokens"] + run["output_tokens"],
               "llm_requests": run["llm_requests"], "tool_calls": run["tool_calls"]},
        timings={k: run[k] for k in ("latency_ms", "retrieval_ms", "embed_ms", "search_ms",
                                     "rerank_ms", "llm_ms", "ttft_ms")},
    )


async def _save_error(session_id: str, question: str, exc: Exception, latency_ms: int, streamed: bool):
    msg = friendly_error(exc)
    log.error("Error del agente: %s", msg, exc_info=exc)
    try:
        await db.save_run(session_id, question, None,
                          {"model": settings.llm_model, "latency_ms": latency_ms, "error": msg,
                           "streamed": streamed}, [], [])
    except Exception:
        log.exception("Tampoco se pudo guardar el error en Postgres")
    return msg


async def _prepare(req: ChatRequest):
    session_id = req.session_id or uuid4().hex
    question = req.question.strip()
    history = await _load_history(session_id)
    # Solo cacheamos preguntas "independientes" (primer turno): las de seguimiento
    # dependen del historial.
    cached = await cache.get_answer(question) if not history else None
    return session_id, question, history, cached


@app.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    t0 = perf_counter()
    session_id, question, history, cached = await _prepare(req)
    if cached:
        result = cached
    else:
        try:
            result = await answer_question(question, history)
        except Exception as exc:
            msg = await _save_error(session_id, question, exc, int((perf_counter() - t0) * 1000), False)
            raise HTTPException(status_code=502, detail=msg)
    return await _persist(session_id, question, history, result,
                          int((perf_counter() - t0) * 1000), bool(cached), False)


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """Server-Sent Events: meta → (search | sources | token | reset)* → done | error."""
    t0 = perf_counter()
    session_id, question, history, cached = await _prepare(req)

    async def gen():
        yield _sse("meta", {"session_id": session_id, "cached": bool(cached)})
        result = cached
        if not cached:
            try:
                async for ev in stream_answer(question, history):
                    if ev["type"] == "final":
                        result = ev["result"]
                    else:
                        yield _sse(ev["type"], ev)
            except Exception as exc:
                msg = await _save_error(session_id, question, exc, int((perf_counter() - t0) * 1000), True)
                yield _sse("error", {"detail": msg})
                return
        else:
            yield _sse("sources", {"sources": cached["sources"]})
            yield _sse("token", {"text": cached["answer"]})
        resp = await _persist(session_id, question, history, result,
                              int((perf_counter() - t0) * 1000), bool(cached), True)
        yield _sse("done", resp.model_dump())

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/conversations/{session_id}/messages")
async def conversation_messages(session_id: str):
    return await db.conversation_messages(session_id)


@app.post("/api/interactions/{run_id}/feedback")
async def feedback(run_id: int, body: FeedbackRequest):
    if not await db.set_feedback(run_id, body.value):
        raise HTTPException(404, "No existe esa interacción")
    return {"ok": True}


@app.get("/api/health")
async def health():
    checks = {}

    async def check(name, coro):
        try:
            resp = await coro
            if isinstance(resp, httpx.Response):
                resp.raise_for_status()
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
def _filters(days: int, model: str | None, cache_hit: bool | None = None,
             errors: bool | None = None, answerable: bool | None = None, q: str | None = None):
    where, params = ["TRUE"], {}
    if days:
        where.append("created_at > now() - make_interval(days => %(days)s)")
        params["days"] = days
    if model:
        where.append("model = %(model)s")
        params["model"] = model
    if cache_hit is not None:
        where.append("cache_hit = %(cache_hit)s")
        params["cache_hit"] = cache_hit
    if errors is not None:
        where.append("error IS NOT NULL" if errors else "error IS NULL")
    if answerable is not None:
        where.append("answerable = %(answerable)s")
        params["answerable"] = answerable
    if q:
        where.append("(question ILIKE %(q)s OR answer ILIKE %(q)s)")
        params["q"] = f"%{q}%"
    return " AND ".join(where), params


@app.get("/api/admin/stats", dependencies=[Depends(require_admin)])
async def admin_stats(days: int = Query(0, ge=0, le=3650), model: str | None = None):
    where, params = _filters(days, model)
    ok = "NOT cache_hit AND error IS NULL"
    summary = await db.fetch_one(f"""
        SELECT count(*)                                              AS total_interactions,
               count(DISTINCT conversation_id)                       AS sessions,
               coalesce(round(avg(latency_ms)), 0)                   AS avg_latency_ms,
               coalesce(round(avg(latency_ms) FILTER (WHERE {ok})), 0) AS avg_latency_llm_ms,
               coalesce(round(avg(latency_ms) FILTER (WHERE cache_hit)), 0) AS avg_latency_cache_ms,
               coalesce(round(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
                              FILTER (WHERE {ok})), 0)               AS p95_latency_ms,
               coalesce(round(avg(ttft_ms) FILTER (WHERE {ok} AND streamed)), 0) AS avg_ttft_ms,
               coalesce(round(avg(retrieval_ms) FILTER (WHERE {ok})), 0) AS avg_retrieval_ms,
               coalesce(round(avg(embed_ms) FILTER (WHERE {ok})), 0)  AS avg_embed_ms,
               coalesce(round(avg(search_ms) FILTER (WHERE {ok})), 0) AS avg_search_ms,
               coalesce(round(avg(rerank_ms) FILTER (WHERE {ok})), 0) AS avg_rerank_ms,
               coalesce(round(avg(llm_ms) FILTER (WHERE {ok})), 0)    AS avg_llm_ms,
               coalesce(sum(input_tokens), 0)                        AS input_tokens,
               coalesce(sum(output_tokens), 0)                       AS output_tokens,
               coalesce(round(avg(input_tokens) FILTER (WHERE {ok})), 0)  AS avg_input_tokens,
               coalesce(round(avg(output_tokens) FILTER (WHERE {ok})), 0) AS avg_output_tokens,
               coalesce(round(avg(tool_calls) FILTER (WHERE {ok}), 2), 0) AS avg_tool_calls,
               coalesce(round(100.0 * avg(CASE WHEN cache_hit THEN 1 ELSE 0 END), 1), 0) AS cache_hit_rate,
               count(*) FILTER (WHERE answerable IS FALSE)           AS unanswerable,
               count(*) FILTER (WHERE error IS NOT NULL)             AS errors,
               count(*) FILTER (WHERE feedback = 1)                  AS thumbs_up,
               count(*) FILTER (WHERE feedback = -1)                 AS thumbs_down
        FROM v_interactions WHERE {where}
    """, params)
    daily = await db.fetch_all(f"""
        SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day,
               count(*) AS interactions,
               coalesce(round(avg(latency_ms)), 0) AS avg_latency_ms,
               coalesce(sum(input_tokens), 0) AS input_tokens,
               coalesce(sum(output_tokens), 0) AS output_tokens
        FROM v_interactions
        WHERE {where} AND created_at > now() - interval '30 days'
        GROUP BY 1 ORDER BY 1
    """, params)
    by_model = await db.fetch_all(f"""
        SELECT model, count(*) AS interactions,
               coalesce(round(avg(latency_ms) FILTER (WHERE NOT cache_hit)), 0) AS avg_latency_ms,
               coalesce(sum(input_tokens), 0) AS input_tokens,
               coalesce(sum(output_tokens), 0) AS output_tokens,
               count(*) FILTER (WHERE error IS NOT NULL) AS errors
        FROM v_interactions WHERE {where} GROUP BY model ORDER BY interactions DESC
    """, params)
    pages = await db.fetch_all(f"""
        SELECT s.page, count(*) AS n FROM run_sources s
        JOIN v_interactions v ON v.id = s.run_id
        WHERE {where} AND s.page IS NOT NULL
        GROUP BY s.page ORDER BY s.page
    """, params)
    models = await db.fetch_all("SELECT DISTINCT model FROM agent_runs ORDER BY 1")
    return {"summary": summary, "daily": daily, "by_model": by_model, "pages": pages,
            "models": [m["model"] for m in models], "model": settings.llm_model,
            "embed_model": settings.embed_model, "rerank_enabled": settings.rerank_enabled,
            "retrieval_mode": settings.retrieval_mode,
            "index": await index_stats(), "redis": await cache.stats()}


@app.get("/api/admin/interactions", dependencies=[Depends(require_admin)])
async def admin_interactions(limit: int = Query(25, le=200), offset: int = 0, q: str | None = None,
                             days: int = 0, model: str | None = None, cache_hit: bool | None = None,
                             errors: bool | None = None, answerable: bool | None = None):
    where, params = _filters(days, model, cache_hit, errors, answerable, q)
    rows = await db.fetch_all(f"""
        SELECT v.id, v.conversation_id AS session_id, v.question, v.answer, v.model,
               v.input_tokens, v.output_tokens, v.input_tokens + v.output_tokens AS total_tokens,
               v.llm_requests, v.tool_calls, v.latency_ms, v.ttft_ms, v.retrieval_ms, v.embed_ms,
               v.search_ms, v.rerank_ms, v.llm_ms, v.cache_hit, v.answerable, v.cited_pages,
               v.error, v.feedback, v.created_at,
               coalesce((SELECT json_agg(json_build_object('page', s.page, 'type', s.chunk_type,
                                                           'score', s.score) ORDER BY s.rank)
                         FROM run_sources s WHERE s.run_id = v.id), '[]') AS sources,
               coalesce((SELECT json_agg(q.query ORDER BY q.seq) FROM run_searches q
                         WHERE q.run_id = v.id), '[]') AS searches
        FROM v_interactions v WHERE {where}
        ORDER BY v.created_at DESC LIMIT %(limit)s OFFSET %(offset)s
    """, params | {"limit": limit, "offset": offset})
    total = await db.fetch_one(f"SELECT count(*) AS n FROM v_interactions WHERE {where}", params)
    return {"total": total["n"], "items": rows}


@app.get("/api/admin/documents", dependencies=[Depends(require_admin)])
async def admin_documents():
    return await db.fetch_all("SELECT * FROM documents ORDER BY ingested_at DESC")


@app.post("/api/admin/search", dependencies=[Depends(require_admin)])
async def admin_search(body: SearchRequest):
    """Prueba la recuperación sin pasar por el LLM (útil para comparar bm25/knn/hybrid)."""
    trace = await search(body.query, mode=body.mode, top_k=body.top_k, use_rerank=body.rerank)
    return {"mode": trace.mode, "reranked": trace.reranked, "embed_ms": int(trace.embed_ms),
            "search_ms": int(trace.search_ms), "rerank_ms": int(trace.rerank_ms),
            "hits": [{k: h.get(k) for k in ("chunk_id", "page", "type", "headings", "score")}
                     | {"text": h["text"][:300]} for h in trace.hits]}


@app.post("/api/admin/cache/clear", dependencies=[Depends(require_admin)])
async def admin_clear_cache():
    return {"deleted": await cache.clear_answers()}
