"""Mide el efecto de Redis en la latencia.

1. Caché de respuestas: cada pregunta se hace dos veces en sesiones nuevas.
   La 1.ª va al agente (miss) y la 2.ª sale de Redis (hit).
2. Caché de embeddings: tiempo de embed_query con y sin la clave en Redis.

Uso:  docker compose exec backend python -m scripts.bench_cache
"""
import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import httpx

from app import cache
from app.config import settings
from app.retrieval import embed_query

QUESTIONS = [
    "¿Qué dispositivos multimodales se utilizaron en el experimento?",
    "¿Cuántos participantes hubo y cuál fue su edad promedio?",
    "¿Qué estímulo auditivo se utilizó y cuánto duró?",
    "¿Cómo se obtuvo la frecuencia cardiaca de los participantes?",
    "¿Qué algoritmos de Py-Feat se usaron para detectar emociones?",
]


async def bench_embeddings(n: int = 10) -> dict:
    texts = [f"electrodermal activity sampling frequency variant {i}" for i in range(n)]
    for t in texts:  # asegurar que no estén en caché
        await cache.r.delete(f"emb:{settings.embed_model}:{cache._h(t)}")
    miss, hit = [], []
    for t in texts:
        t0 = time.perf_counter(); await embed_query(t); miss.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter(); await embed_query(t); hit.append((time.perf_counter() - t0) * 1000)
    return {"miss_ms": round(statistics.mean(miss), 1), "hit_ms": round(statistics.mean(hit), 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--out", default="/eval/cache_results")
    args = ap.parse_args()

    rows = []
    with httpx.Client(timeout=600, headers={"X-Admin-Token": settings.admin_token}) as c:
        c.post(f"{args.url}/api/admin/cache/clear")
        for i, q in enumerate(QUESTIONS):
            res = []
            for attempt in ("miss", "hit"):
                t0 = time.perf_counter()
                d = c.post(f"{args.url}/api/chat", json={"question": q, "session_id": f"bench-{time.time()}-{i}-{attempt}"}).json()
                res.append(((time.perf_counter() - t0) * 1000, d["cached"]))
            rows.append({"question": q, "miss_ms": round(res[0][0]), "hit_ms": round(res[1][0]),
                         "second_was_cached": res[1][1]})
            print(rows[-1])
    emb = asyncio.run(bench_embeddings())

    miss = statistics.mean(r["miss_ms"] for r in rows)
    hit = statistics.mean(r["hit_ms"] for r in rows)
    result = {"answers": rows, "answer_miss_avg_ms": round(miss), "answer_hit_avg_ms": round(hit),
              "speedup_x": round(miss / hit, 1), "embeddings": emb}
    out = Path(args.out)
    out.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    md = ["# Efecto de Redis en la latencia", "",
          "## Caché de respuestas (misma pregunta, sesión nueva)", "",
          "| Pregunta | Sin caché (ms) | Con caché Redis (ms) |", "|---|---|---|"]
    md += [f"| {r['question']} | {r['miss_ms']:,} | {r['hit_ms']:,} |" for r in rows]
    md += [f"| **Promedio** | **{round(miss):,}** | **{round(hit):,}** (≈{result['speedup_x']}× más rápido) |", "",
           "## Caché de embeddings de consultas (vLLM vs Redis)", "",
           "| | Latencia media (ms) |", "|---|---|",
           f"| Embedding calculado en vLLM (miss) | {emb['miss_ms']} |",
           f"| Embedding leído de Redis (hit) | {emb['hit_ms']} |"]
    out.with_suffix(".md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
