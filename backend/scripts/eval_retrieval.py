"""Evidencia de recuperación: compara BM25, kNN, híbrida (RRF) e híbrida + rerank.

Para cada pregunta "respondible" de eval/questions.json mide si los fragmentos
recuperados caen en las páginas esperadas:
  - Hit@k : al menos un fragmento del top-k está en una página esperada
  - MRR   : 1 / posición del primer fragmento correcto (0 si no aparece en el top-k)
  - Latencia media de la búsqueda (embedding + OpenSearch + rerank)

Se evalúan dos conjuntos de consultas:
  - "es": la pregunta del usuario en español tal cual (el paper está en inglés).
  - "en": consulta corta en inglés, como las que escribe el agente al llamar a
    `buscar_en_paper` (campo query_en).

Uso (dentro del contenedor backend):
    docker compose exec backend python -m scripts.eval_retrieval
"""
import argparse
import asyncio
import json
from pathlib import Path

from app.retrieval import os_client, search

CONFIGS = [
    ("BM25 (léxica)", "bm25", False),
    ("kNN (vectorial)", "knn", False),
    ("Híbrida RRF", "hybrid", False),
    ("Híbrida RRF + rerank", "hybrid", True),
]


def first_hit_rank(hits: list[dict], expected: set[int]) -> int | None:
    for i, h in enumerate(hits, 1):
        pages = set(h.get("pages") or ([h["page"]] if h.get("page") else []))
        if pages & expected:
            return i
    return None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="/eval/questions.json")
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--out", default="/eval/retrieval_results")
    args = ap.parse_args()

    qs = [q for q in json.load(open(args.file, encoding="utf-8")) if q.get("answerable", True)]
    # calentar (primer embedding / compilación de vLLM)
    await search("warm up", mode="hybrid", use_rerank=True)

    summary, per_q = [], {q["id"]: {"question": q["question"]} for q in qs}
    for lang in ("es", "en"):
        for name, mode, rr in CONFIGS:
            hits1 = hits3 = hitsk = 0
            mrr = lat = 0.0
            for q in qs:
                exp = set(q["expected_pages"])
                text = q["question"] if lang == "es" else q.get("query_en", q["question"])
                tr = await search(text, mode=mode, top_k=args.k, use_rerank=rr)
                rank = first_hit_rank(tr.hits, exp)
                hits1 += rank == 1
                hits3 += rank is not None and rank <= 3
                hitsk += rank is not None
                mrr += 1 / rank if rank else 0
                lat += tr.embed_ms + tr.search_ms + tr.rerank_ms
                per_q[q["id"]][f"{lang}:{name}"] = rank
                print(f"{lang} {name:22} {q['id']} rank={rank}")
            n = len(qs)
            summary.append({"lang": lang, "config": name, "hit@1": round(hits1 / n, 3),
                            "hit@3": round(hits3 / n, 3), f"hit@{args.k}": round(hitsk / n, 3),
                            "mrr": round(mrr / n, 3), "avg_ms": round(lat / n)})
    await os_client.close()

    out = Path(args.out)
    out.with_suffix(".json").write_text(json.dumps({"summary": summary, "per_question": per_q},
                                                   ensure_ascii=False, indent=1), encoding="utf-8")
    k = f"hit@{args.k}"
    lines = [f"# Evaluación de recuperación ({len(qs)} preguntas respondibles, top-{args.k})", "",
             "Consulta **es** = pregunta del usuario en español · **en** = consulta en inglés como la que "
             "genera el agente.", "",
             f"| Consulta | Configuración | Hit@1 | Hit@3 | Hit@{args.k} | MRR | Latencia media (ms) |",
             "|---|---|---|---|---|---|---|"]
    lines += [f"| {s['lang']} | {s['config']} | {s['hit@1']:.2f} | {s['hit@3']:.2f} | {s[k]:.2f} | "
              f"{s['mrr']:.3f} | {s['avg_ms']} |" for s in summary]
    cols = [f"{lang}:{c[0]}" for lang in ("es", "en") for c in CONFIGS]
    lines += ["", "## Posición del primer fragmento correcto por pregunta (— = no está en el top-k)", "",
              "| id | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for qid, row in per_q.items():
        lines.append(f"| {qid} | " + " | ".join(str(row[c]) if row[c] else "—" for c in cols) + " |")
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:14]))


if __name__ == "__main__":
    asyncio.run(main())
