# Evaluación de recuperación (20 preguntas respondibles, top-6)

Consulta **es** = pregunta del usuario en español · **en** = consulta en inglés como la que genera el agente.

| Consulta | Configuración | Hit@1 | Hit@3 | Hit@6 | MRR | Latencia media (ms) |
|---|---|---|---|---|---|---|
| es | BM25 (léxica) | 0.10 | 0.40 | 0.45 | 0.229 | 7 |
| es | kNN (vectorial) | 0.80 | 0.95 | 0.95 | 0.867 | 11 |
| es | Híbrida RRF | 0.25 | 0.70 | 0.90 | 0.491 | 15 |
| es | Híbrida RRF + rerank | 0.70 | 0.95 | 0.95 | 0.817 | 8835 |
| en | BM25 (léxica) | 0.90 | 0.95 | 0.95 | 0.917 | 6 |
| en | kNN (vectorial) | 0.85 | 0.95 | 0.95 | 0.900 | 108 |
| en | Híbrida RRF | 0.90 | 0.95 | 0.95 | 0.925 | 13 |
| en | Híbrida RRF + rerank | 0.75 | 0.90 | 0.95 | 0.829 | 8056 |

## Posición del primer fragmento correcto por pregunta (— = no está en el top-k)

| id | es:BM25 (léxica) | es:kNN (vectorial) | es:Híbrida RRF | es:Híbrida RRF + rerank | en:BM25 (léxica) | en:kNN (vectorial) | en:Híbrida RRF | en:Híbrida RRF + rerank |
|---|---|---|---|---|---|---|---|---|
| q01 | 3 | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| q02 | — | — | — | — | — | — | — | — |
| q03 | — | 1 | 2 | 1 | 3 | 1 | 2 | 1 |
| q04 | — | 1 | 2 | 2 | 1 | 1 | 1 | 1 |
| q05 | — | 1 | 2 | 1 | 1 | 1 | 1 | 1 |
| q06 | — | 1 | 4 | 1 | 1 | 1 | 1 | 1 |
| q07 | — | 1 | 6 | 1 | 1 | 1 | 1 | 1 |
| q08 | 3 | 1 | 2 | 2 | 1 | 1 | 1 | 1 |
| q09 | — | 1 | 3 | 1 | 1 | 1 | 1 | 1 |
| q10 | — | 1 | 5 | 1 | 1 | 1 | 1 | 1 |
| q11 | — | 2 | 3 | 2 | 1 | 2 | 1 | 2 |
| q12 | 1 | 2 | 2 | 1 | 1 | 1 | 1 | 1 |
| q13 | 2 | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| q14 | 1 | 1 | 1 | 3 | 1 | 1 | 1 | 2 |
| q15 | 3 | 3 | 3 | 1 | 1 | 2 | 1 | 3 |
| q16 | 3 | 1 | 5 | 1 | 1 | 1 | 1 | 1 |
| q17 | — | 1 | 2 | 1 | 1 | 1 | 1 | 1 |
| q18 | 2 | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| q19 | 4 | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| q20 | — | 1 | — | 2 | 1 | 1 | 1 | 4 |
