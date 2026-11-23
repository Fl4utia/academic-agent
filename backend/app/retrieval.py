"""Búsqueda híbrida en OpenSearch (BM25 + vectores) con fusión RRF y rerank opcional."""
import logging

import httpx
from opensearchpy import AsyncOpenSearch

from . import cache
from .config import settings

log = logging.getLogger(__name__)

os_client = AsyncOpenSearch(hosts=[settings.opensearch_url], use_ssl=False, verify_certs=False)
http = httpx.AsyncClient(timeout=120)

SOURCE_EXCLUDES = {"excludes": ["embedding"]}


async def embed_query(text: str) -> list[float]:
    cached = await cache.get_embedding(text)
    if cached:
        return cached
    resp = await http.post(
        f"{settings.embed_base_url}/embeddings",
        json={"model": settings.embed_model, "input": [settings.embed_query_prefix + text]},
    )
    resp.raise_for_status()
    vec = resp.json()["data"][0]["embedding"]
    await cache.set_embedding(text, vec)
    return vec


def _rrf(result_lists: list[list[dict]], k: int = 60) -> list[dict]:
    """Reciprocal Rank Fusion: combina rankings de BM25 y kNN."""
    scores: dict[str, float] = {}
    docs: dict[str, dict] = {}
    for results in result_lists:
        for rank, hit in enumerate(results):
            cid = hit["_source"]["chunk_id"]
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)
            docs[cid] = hit["_source"]
    ordered = sorted(scores, key=scores.get, reverse=True)
    return [{**docs[c], "score": round(scores[c], 5)} for c in ordered]


async def rerank(query: str, docs: list[dict], top_n: int) -> list[dict]:
    try:
        resp = await http.post(
            f"{settings.rerank_base_url}/v1/rerank",
            json={"model": settings.rerank_model, "query": query,
                  "documents": [d["text"] for d in docs], "top_n": top_n},
        )
        resp.raise_for_status()
        out = []
        for item in resp.json()["results"]:
            d = docs[item["index"]]
            out.append({**d, "score": round(float(item["relevance_score"]), 5), "reranked": True})
        return out
    except Exception as exc:  # el rerank es opcional: si falla seguimos sin él
        log.warning("Rerank falló, uso orden RRF: %s", exc)
        return docs[:top_n]


async def hybrid_search(query: str, top_k: int | None = None) -> list[dict]:
    top_k = top_k or settings.top_k
    cand = settings.candidates_k
    vec = await embed_query(query)

    bm25 = await os_client.search(index=settings.opensearch_index, body={
        "size": cand, "_source": SOURCE_EXCLUDES,
        "query": {"multi_match": {"query": query,
                                  "fields": ["text", "headings^2", "caption^2"]}},
    })
    knn = await os_client.search(index=settings.opensearch_index, body={
        "size": cand, "_source": SOURCE_EXCLUDES,
        "query": {"knn": {"embedding": {"vector": vec, "k": cand}}},
    })
    fused = _rrf([bm25["hits"]["hits"], knn["hits"]["hits"]])

    if settings.rerank_enabled and fused:
        return await rerank(query, fused[:cand], top_k)
    return fused[:top_k]


async def index_stats() -> dict:
    try:
        count = await os_client.count(index=settings.opensearch_index)
        return {"index": settings.opensearch_index, "chunks": count["count"]}
    except Exception as exc:
        return {"index": settings.opensearch_index, "chunks": 0, "error": str(exc)}
