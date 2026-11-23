"""Evaluación: prueba que el agente responde lo que dice el paper.

Para cada pregunta de eval/questions.json verifica:
  - page_hit: alguna fuente recuperada está en las páginas esperadas
  - keyword_recall: fracción de palabras clave esperadas que aparecen en la respuesta
  - cites_pages: la respuesta incluye citas del tipo [p. N]

Uso (desde tu máquina):
    python backend/scripts/eval.py --url http://localhost:8080 --file eval/questions.json
"""
import argparse
import csv
import json
import re
import time

import httpx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--file", default="eval/questions.json")
    ap.add_argument("--out", default="eval/results.csv")
    args = ap.parse_args()

    questions = json.load(open(args.file, encoding="utf-8"))
    rows = []
    with httpx.Client(timeout=300, headers={"ngrok-skip-browser-warning": "1"}) as client:
        for i, q in enumerate(questions, 1):
            t0 = time.perf_counter()
            # session_id nuevo por pregunta: evaluamos preguntas independientes
            r = client.post(f"{args.url}/api/chat", json={"question": q["question"],
                                                          "session_id": f"eval-{time.time()}-{i}"})
            r.raise_for_status()
            data = r.json()
            answer = data["answer"].lower()
            pages = {s.get("page") for s in data["sources"]}
            expected_pages = set(q.get("expected_pages", []))
            kws = [k.lower() for k in q.get("keywords", [])]
            row = {
                "question": q["question"],
                "page_hit": bool(pages & expected_pages) if expected_pages else None,
                "keyword_recall": round(sum(k in answer for k in kws) / len(kws), 2) if kws else None,
                "cites_pages": bool(re.search(r"\[p\.\s*\d+", data["answer"])),
                "latency_s": round(time.perf_counter() - t0, 2),
                "input_tokens": data["usage"]["input_tokens"],
                "output_tokens": data["usage"]["output_tokens"],
                "answer": data["answer"].replace("\n", " ")[:300],
            }
            rows.append(row)
            print(f"[{i}/{len(questions)}] page_hit={row['page_hit']} kw={row['keyword_recall']} "
                  f"cita={row['cites_pages']} {row['latency_s']}s  {q['question'][:60]}")

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)

    def avg(key):
        vals = [r[key] for r in rows if r[key] is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    print("\n=== Resumen ===")
    print(f"Page hit rate:     {avg('page_hit')}")
    print(f"Keyword recall:    {avg('keyword_recall')}")
    print(f"Respuestas c/cita: {avg('cites_pages')}")
    print(f"Latencia promedio: {avg('latency_s')} s")
    print(f"Resultados en {args.out}")


if __name__ == "__main__":
    main()
