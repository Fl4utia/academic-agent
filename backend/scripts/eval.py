"""Evaluación de respuestas del agente (end-to-end, vía la API) + LLM como juez.

Para cada pregunta de eval/questions.json:
  - page_hit        : alguna fuente recuperada está en las páginas esperadas
  - cite_ok         : la respuesta cita [p. N] con al menos una página esperada
  - keyword_recall  : fracción de palabras clave esperadas presentes (admite "a|b")
  - answerable_ok   : el agente acierta si la pregunta se puede o no responder con el paper
  - juez (LLM distinto al que responde, JUDGE_MODEL):
        faithfulness  1–5  ¿todo lo que dice está respaldado por los fragmentos?
        relevance     1–5  ¿responde a lo que se preguntó?
        correctness   1–5  ¿coincide con la respuesta de referencia?

Uso (dentro del contenedor backend, que ya tiene httpx y alcanza a Ollama):
    docker compose exec backend python -m scripts.eval
"""
import argparse
import csv
import json
import re
import time
from pathlib import Path

import httpx

from app.config import settings

JUDGE_PROMPT = """Eres un evaluador estricto de sistemas RAG. Evalúa la RESPUESTA de un asistente
a una PREGUNTA sobre un artículo científico.

PREGUNTA: {question}

RESPUESTA DE REFERENCIA (correcta): {reference}

FRAGMENTOS QUE RECIBIÓ EL ASISTENTE:
{context}

RESPUESTA DEL ASISTENTE:
{answer}

Califica de 1 a 5 (enteros):
- faithfulness: 5 = cada afirmación está respaldada por los fragmentos; 1 = inventa información.
  Si el asistente dice correctamente que el artículo no trata el tema, faithfulness = 5.
- relevance: 5 = responde directamente a la pregunta; 1 = no tiene relación.
- correctness: 5 = equivalente a la referencia; 3 = parcialmente correcta; 1 = incorrecta.
Devuelve SOLO un JSON: {{"faithfulness": n, "relevance": n, "correctness": n, "comment": "breve"}}"""


def judge(client: httpx.Client, q: dict, data: dict) -> dict:
    context = "\n---\n".join(f"[p. {s.get('page')}] {s['text']}" for s in data["sources"][:6]) or "(ninguno)"
    prompt = JUDGE_PROMPT.format(question=q["question"], reference=q.get("reference", ""),
                                 context=context, answer=data["answer"])
    try:
        r = client.post(f"{settings.ollama_base_url}/v1/chat/completions", json={
            "model": settings.judge_model, "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        }, timeout=300)
        r.raise_for_status()
        out = json.loads(r.json()["choices"][0]["message"]["content"])
        return {k: int(out.get(k, 0)) for k in ("faithfulness", "relevance", "correctness")} | \
               {"judge_comment": str(out.get("comment", ""))[:200]}
    except Exception as exc:
        return {"faithfulness": None, "relevance": None, "correctness": None,
                "judge_comment": f"juez falló: {exc}"}


def kw_hit(kw: str, text: str) -> bool:
    return any(alt.lower() in text for alt in kw.split("|"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--file", default="/eval/questions.json")
    ap.add_argument("--out", default="/eval/results")
    ap.add_argument("--no-judge", action="store_true")
    args = ap.parse_args()

    questions = json.load(open(args.file, encoding="utf-8"))
    rows = []
    with httpx.Client(timeout=600, headers={"ngrok-skip-browser-warning": "1",
                                            "X-Admin-Token": settings.admin_token}) as client:
        # Sin caché de respuestas: medimos al agente real
        client.post(f"{args.url}/api/admin/cache/clear")
        for i, q in enumerate(questions, 1):
            t0 = time.perf_counter()
            r = client.post(f"{args.url}/api/chat", json={"question": q["question"],
                                                          "session_id": f"eval-{int(time.time())}-{i}"})
            if r.status_code != 200:
                print(f"[{i}] ERROR {r.status_code}: {r.text[:200]}")
                rows.append({"id": q["id"], "question": q["question"], "error": r.text[:200]})
                continue
            data = r.json()
            answer = data["answer"].lower()
            exp = set(q.get("expected_pages", []))
            pages = {p for s in data["sources"] for p in (s.get("pages") or ([s["page"]] if s.get("page") else []))}
            kws = q.get("keywords", [])
            row = {
                "id": q["id"], "category": q.get("category", ""), "question": q["question"],
                "expected_answerable": q.get("answerable", True),
                "agent_answerable": data["answerable"],
                "answerable_ok": data["answerable"] == q.get("answerable", True),
                "page_hit": bool(pages & exp) if exp else None,
                "cite_ok": bool(set(data["cited_pages"]) & exp) if exp else None,
                "keyword_recall": round(sum(kw_hit(k, answer) for k in kws) / len(kws), 2) if kws else None,
                "cited_pages": data["cited_pages"], "searches": data["searches"],
                "latency_s": round(time.perf_counter() - t0, 2),
                "ttft_s": round((data["timings"].get("ttft_ms") or 0) / 1000, 2),
                "retrieval_ms": data["timings"]["retrieval_ms"], "llm_ms": data["timings"]["llm_ms"],
                "input_tokens": data["usage"]["input_tokens"], "output_tokens": data["usage"]["output_tokens"],
                "answer": data["answer"].replace("\n", " "),
            }
            if not args.no_judge:
                row |= judge(client, q, data)
            rows.append(row)
            print(f"[{i}/{len(questions)}] ok={row['answerable_ok']} page={row['page_hit']} cita={row['cite_ok']} "
                  f"kw={row['keyword_recall']} F={row.get('faithfulness')} R={row.get('relevance')} "
                  f"C={row.get('correctness')} {row['latency_s']}s  {q['question'][:50]}")

    out = Path(args.out)
    fields = sorted({k for r in rows for k in r}, key=lambda k: list(rows[0]).index(k) if k in rows[0] else 99)
    with open(out.with_suffix(".csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    out.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    ok = [r for r in rows if "error" not in r]

    def avg(key, subset=None):
        vals = [r[key] for r in (subset or ok) if r.get(key) is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    resp = [r for r in ok if r["expected_answerable"]]
    unans = [r for r in ok if not r["expected_answerable"]]
    summary = {
        "preguntas": len(rows), "errores": len(rows) - len(ok),
        "page_hit_rate": avg("page_hit"), "cita_correcta": avg("cite_ok"),
        "keyword_recall": avg("keyword_recall"),
        "acierto_respondible": avg("answerable_ok"),
        "rechazo_correcto_fuera_de_alcance": avg("answerable_ok", unans) if unans else None,
        "faithfulness": avg("faithfulness"), "relevance": avg("relevance"),
        "correctness": avg("correctness", resp),
        "latencia_s": avg("latency_s"), "ttft_s": avg("ttft_s"),
        "tokens_in": avg("input_tokens"), "tokens_out": avg("output_tokens"),
        "llm_model": settings.llm_model, "judge_model": settings.judge_model,
        "retrieval_mode": settings.retrieval_mode, "rerank": settings.rerank_enabled,
    }
    md = ["# Evaluación de respuestas del agente", "",
          f"LLM: `{settings.llm_model}` · Juez: `{settings.judge_model}` · Recuperación: "
          f"`{settings.retrieval_mode}` · Rerank: `{settings.rerank_enabled}` · {len(rows)} preguntas", "",
          "| Métrica | Valor |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in summary.items() if k not in ("llm_model", "judge_model", "retrieval_mode", "rerank")]
    md += ["", "## Detalle por pregunta", "",
           "| id | Tipo | Pregunta | ¿Respondible? (esp/agente) | Pág. recuperada | Cita OK | Keywords | F | R | C | s |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    yn = {True: "✓", False: "✗", None: "—"}
    for r in ok:
        md.append(f"| {r['id']} | {r['category']} | {r['question']} | {yn[r['expected_answerable']]}/"
                  f"{yn[r['agent_answerable']]} | {yn[r['page_hit']]} | {yn[r['cite_ok']]} | "
                  f"{r['keyword_recall'] if r['keyword_recall'] is not None else '—'} | {r.get('faithfulness', '—')} | "
                  f"{r.get('relevance', '—')} | {r.get('correctness', '—')} | {r['latency_s']} |")
    md += ["", "## Respuestas", ""]
    for r in ok:
        md += [f"**{r['id']}. {r['question']}**  ", f"> {r['answer']}", ""]
        if r.get("judge_comment"):
            md += [f"_Juez:_ {r['judge_comment']}", ""]
    out.with_suffix(".md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n=== Resumen ===")
    for k, v in summary.items():
        print(f"{k:36} {v}")


if __name__ == "__main__":
    main()
