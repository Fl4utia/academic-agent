"""Redis: caché de respuestas, caché de embeddings e historial de conversación."""
import hashlib
import json

import redis.asyncio as redis

from .config import settings

r = redis.from_url(settings.redis_url, decode_responses=True)


def _norm(text: str) -> str:
    return " ".join(text.lower().strip().split())


def _h(text: str) -> str:
    return hashlib.sha256(_norm(text).encode()).hexdigest()


# --- Caché de respuestas (solo preguntas sin contexto previo) ---------------
async def get_answer(question: str) -> dict | None:
    raw = await r.get(f"answer:{_h(question)}")
    return json.loads(raw) if raw else None


async def set_answer(question: str, payload: dict) -> None:
    await r.set(f"answer:{_h(question)}", json.dumps(payload), ex=settings.cache_ttl_seconds)


# --- Caché de embeddings de consultas ---------------------------------------
async def get_embedding(text: str) -> list[float] | None:
    raw = await r.get(f"emb:{settings.embed_model}:{_h(text)}")
    return json.loads(raw) if raw else None


async def set_embedding(text: str, vec: list[float]) -> None:
    await r.set(f"emb:{settings.embed_model}:{_h(text)}", json.dumps(vec), ex=7 * 86400)


# --- Historial de conversación por sesión ------------------------------------
async def get_history(session_id: str) -> list[dict]:
    items = await r.lrange(f"history:{session_id}", 0, -1)
    return [json.loads(i) for i in items]


async def append_history(session_id: str, question: str, answer: str) -> None:
    key = f"history:{session_id}"
    await r.rpush(key, json.dumps({"q": question, "a": answer}))
    await r.ltrim(key, -settings.history_turns, -1)
    await r.expire(key, 2 * 86400)


async def stats() -> dict:
    info = await r.info("memory")
    keys = await r.dbsize()
    return {"keys": keys, "used_memory_human": info.get("used_memory_human")}
