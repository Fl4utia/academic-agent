"""Redis: caché de respuestas, caché de embeddings de consultas e historial por sesión.

- answer:*   respuesta completa de preguntas de primer turno (evita LLM + búsqueda).
- emb:*      embedding de cada consulta (evita llamar a vLLM).
- history:*  últimos turnos de la conversación (lectura rápida; Postgres es la fuente de verdad).
- stats:*    contadores de aciertos/fallos para medir el efecto del caché en /admin.
"""
import hashlib
import json

import redis.asyncio as redis

from .config import settings

r = redis.from_url(settings.redis_url, decode_responses=True)


def _norm(text: str) -> str:
    return " ".join(text.lower().strip().split())


def _h(text: str) -> str:
    return hashlib.sha256(_norm(text).encode()).hexdigest()


def _answer_key(question: str) -> str:
    # La clave incluye modelo y configuración de recuperación: si cambian, no se reutiliza.
    cfg = f"{settings.llm_model}|{settings.retrieval_mode}|{settings.rerank_enabled}|{settings.top_k}"
    return f"answer:{_h(cfg)[:12]}:{_h(question)}"


async def _count(name: str) -> None:
    try:
        await r.incr(f"stats:{name}")
    except Exception:
        pass


# --- Caché de respuestas (solo preguntas sin contexto previo) ---------------
async def get_answer(question: str) -> dict | None:
    raw = await r.get(_answer_key(question))
    await _count("answer_hit" if raw else "answer_miss")
    return json.loads(raw) if raw else None


async def set_answer(question: str, payload: dict) -> None:
    await r.set(_answer_key(question), json.dumps(payload), ex=settings.cache_ttl_seconds)


# --- Caché de embeddings de consultas ---------------------------------------
async def get_embedding(text: str) -> list[float] | None:
    raw = await r.get(f"emb:{settings.embed_model}:{_h(text)}")
    await _count("emb_hit" if raw else "emb_miss")
    return json.loads(raw) if raw else None


async def set_embedding(text: str, vec: list[float]) -> None:
    await r.set(f"emb:{settings.embed_model}:{_h(text)}", json.dumps(vec), ex=7 * 86400)


# --- Historial de conversación por sesión ------------------------------------
async def get_history(session_id: str) -> list[dict] | None:
    """None si la sesión no está en Redis (expiró o se reinició): se lee de Postgres."""
    key = f"history:{session_id}"
    if not await r.exists(key):
        return None
    return [json.loads(i) for i in await r.lrange(key, 0, -1)]


async def set_history(session_id: str, turns: list[dict]) -> None:
    key = f"history:{session_id}"
    async with r.pipeline(transaction=True) as p:
        p.delete(key)
        if turns:
            p.rpush(key, *[json.dumps(t) for t in turns])
        p.expire(key, 2 * 86400)
        await p.execute()


async def append_history(session_id: str, question: str, answer: str) -> None:
    key = f"history:{session_id}"
    await r.rpush(key, json.dumps({"q": question, "a": answer}))
    await r.ltrim(key, -settings.history_turns, -1)
    await r.expire(key, 2 * 86400)


async def clear_answers() -> int:
    n = 0
    async for key in r.scan_iter("answer:*"):
        await r.delete(key)
        n += 1
    return n


async def stats() -> dict:
    info = await r.info("memory")
    keys = await r.dbsize()
    names = ["answer_hit", "answer_miss", "emb_hit", "emb_miss"]
    vals = await r.mget([f"stats:{n}" for n in names])
    counters = {n: int(v or 0) for n, v in zip(names, vals)}
    return {"keys": keys, "used_memory_human": info.get("used_memory_human"), **counters}
