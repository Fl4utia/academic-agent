"""Búsqueda en OpenSearch: BM25, kNN o híbrida (fusión RRF) con rerank opcional.

Cada búsqueda devuelve también los tiempos por etapa (embedding, búsqueda, rerank)
para guardarlos en PostgreSQL y mostrarlos en /admin.
"""
import logging
from dataclasses import dataclass, field
from time import perf_counter

import httpx
from opensearchpy import AsyncOpenSearch

from . import cache
from .config import settings

log = logging.getLogger(__name__)

os_client = AsyncOpenSearch(hosts=[settings.opensearch_url], use_ssl=False, verify_certs=False)
http = httpx.AsyncClient(timeout=120)

SOURCE_EXCLUDES = {"excludes": ["embedding"]}
MODES = ("bm25", "knn", "hybrid")


class RetrievalError(RuntimeError):
    """Falla de OpenSearch o del servidor de embeddings."""


@dataclass
class SearchTrace:
    query: str
    mode: str
    reranked: bool = False
    embed_ms: float = 0.0
    embed_cache_hit: bool = False
    search_ms: float = 0.0
    rerank_ms: float = 0.0
    hits: list[dict] = field(default_factory=list)


async def embed_query(text: str) -> tuple[list[float], bool]:
    """Devuelve (vector, cache_hit). Los embeddings de consultas se cachean en Redis."""
    cached = await cache.get_embedding(text)
    if cached:
        return cached, True
    resp = await http.post(
        f"{settings.embed_base_url}/embeddings",
        json={"model": settings.embed_model, "input": [settings.embed_query_prefix + text]},
    )
    resp.raise_for_status()
    vec = resp.json()["data"][0]["embedding"]
    await cache.set_embedding(text, vec)
    return vec, False


def _rrf(result_lists: list[list[dict]], k: int = 60) -> list[dict]:
    """Reciprocal Rank Fusion: combina rankings de BM25 y kNN sin normalizar scores."""
    scores: dict[str, float] = {}
    docs: dict[str, dict] = {}
    for results in result_lists:
        for rank, hit in enumerate(results):
            cid = hit["_source"]["chunk_id"]
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)
            docs[cid] = hit["_source"]
    ordered = sorted(scores, key=scores.get, reverse=True)
    return [{**docs[c], "score": round(scores[c], 5)} for c in ordered]


def _plain(hits: list[dict]) -> list[dict]:
    return [{**h["_source"], "score": round(float(h["_score"]), 5)} for h in hits]


async def rerank(query: str, docs: list[dict], top_n: int) -> list[dict]:
    try:
        resp = await http.post(
            f"{settings.rerank_base_url}/v1/rerank",
            json={"model": settings.rerank_model, "query": query,
                  "documents": [d["text"][:settings.rerank_max_chars] for d in docs], "top_n": top_n},
        )
        resp.raise_for_status()
        out = []
        for item in resp.json()["results"]:
            d = docs[item["index"]]
            out.append({**d, "score": round(float(item["relevance_score"]), 5), "reranked": True})
        return out
    except Exception as exc:  # el rerank es opcional: si falla seguimos sin él
        log.warning("Rerank falló, uso el orden previo: %s", exc)
        return docs[:top_n]


async def search(query: str, mode: str | None = None, top_k: int | None = None,
                 use_rerank: bool | None = None) -> SearchTrace:
    mode = mode or settings.retrieval_mode
    if mode not in MODES:
        raise ValueError(f"mode debe ser uno de {MODES}")
    top_k = top_k or settings.top_k
    use_rerank = settings.rerank_enabled if use_rerank is None else use_rerank
    cand = settings.candidates_k
    trace = SearchTrace(query=query, mode=mode)
    idx = settings.opensearch_index

    try:
        lists = []
        if mode in ("knn", "hybrid"):
            t0 = perf_counter()
            vec, trace.embed_cache_hit = await embed_query(query)
            trace.embed_ms = (perf_counter() - t0) * 1000
        t0 = perf_counter()
        if mode in ("bm25", "hybrid"):
            bm25 = await os_client.search(index=idx, body={
                "size": cand, "_source": SOURCE_EXCLUDES,
                "query": {"multi_match": {"query": query,
                                          "fields": ["text", "headings^2", "caption^2"]}},
            })
            lists.append(bm25["hits"]["hits"])
        if mode in ("knn", "hybrid"):
            knn = await os_client.search(index=idx, body={
                "size": cand, "_source": SOURCE_EXCLUDES,
                "query": {"knn": {"embedding": {"vector": vec, "k": cand}}},
            })
            lists.append(knn["hits"]["hits"])
        trace.search_ms = (perf_counter() - t0) * 1000
    except Exception as exc:
        raise RetrievalError(f"{type(exc).__name__}: {exc}") from exc

    ranked = _rrf(lists) if mode == "hybrid" else _plain(lists[0])
    if use_rerank and ranked:
        t0 = perf_counter()
        trace.hits = await rerank(query, ranked[:settings.rerank_candidates], top_k)
        trace.rerank_ms = (perf_counter() - t0) * 1000
        trace.reranked = any(h.get("reranked") for h in trace.hits)
    else:
        trace.hits = ranked[:top_k]
    return trace


async def index_stats() -> dict:
    try:
        count = await os_client.count(index=settings.opensearch_index)
        return {"index": settings.opensearch_index, "chunks": count["count"]}
    except Exception as exc:
        return {"index": settings.opensearch_index, "chunks": 0, "error": str(exc)}
