# 📚 Academic Agent: preguntas y respuestas sobre un artículo científico

Agente RAG que responde preguntas **solo con base en un artículo** (texto, tablas y figuras), cita la página de origen, reconoce cuándo algo no está en el artículo, transmite la respuesta en *streaming* en una UI de chat en React y registra estadísticas en un panel `/admin`.

**Artículo indexado:** Morán-Mirabal, L.F. *et al.* (2025). *NPFC-Test: A Multimodal Dataset from an Interactive Digital Assessment Using Wearables and Self-Reports.* **Data** 10(7), 103. MDPI. <https://doi.org/10.3390/data10070103> · `data/papers/data-10-00103-v2.pdf` · licencia CC BY 4.0.

> ⚠️ **Sobre el criterio 1 de la rúbrica (survey Q1):** este artículo es un *Data Descriptor*, no un survey, y la revista *Data* (MDPI, ISSN 2306-5729) aparece como **Q2** en JCR (*Multidisciplinary Sciences*) y en CiteScore (*Information Systems*), según el [folleto de MDPI](https://pub.mdpi-res.com/journals/176/flyer.pdf). Si se necesita el puntaje completo hay que cambiar el PDF por un survey Q1 y verificarlo en [SCImago](https://www.scimagojr.com/) o JCR. El sistema es independiente del paper: basta con poner otro PDF en `data/papers/` y re-ingerir (ver *Cambiar de paper*).

## Arquitectura

```mermaid
flowchart LR
    U[Usuario] -->|HTTPS| NG[ngrok]
    NG --> FE[React + nginx :8080]
    FE -->|/api · SSE streaming| BE[FastAPI + Pydantic AI]
    BE <-->|caché respuestas · embeddings · historial| R[(Redis)]
    BE <-->|conversaciones · mensajes · métricas| PG[(PostgreSQL)]
    BE -->|tool: buscar_en_paper| OS[(OpenSearch<br/>BM25 + kNN HNSW)]
    BE -->|LLM · tool calling| OL[Ollama · qwen3:8b<br/>Metal GPU]
    BE -->|embedding de la consulta| VE[vLLM · Nemotron-3-Embed-1B]
    BE -.->|opcional| VR[vLLM · nemotron-rerank-1b-v2]

    subgraph Ingesta [Ingesta automática al primer docker compose up]
      PDF[PDF] --> DL[Docling: layout, TableFormer, figuras]
      DL -->|imágenes de figuras| VLM[Ollama · Qwen2.5-VL-7B]
      DL -->|chunks jerárquicos + tablas| VE2[vLLM · embeddings]
      VLM --> VE2 --> OS
    end
```

### ¿Dónde se usa cada pieza del stack?

| Tecnología | Uso en el proyecto | Archivo |
|---|---|---|
| **Docling** | Convierte el PDF: secciones, tablas (TableFormer → Markdown con caption), figuras con caption y *chunking* jerárquico (`HybridChunker`) con metadatos de sección y página | `backend/app/ingest.py` |
| **Hugging Face** | Origen de los modelos de embeddings y reranker (los descarga vLLM), del tokenizer del chunker y de los modelos de layout de Docling | `docker-compose*.yml`, `ingest.py` |
| **vLLM** | Sirve `nvidia/Nemotron-3-Embed-1B-BF16` (embeddings de 2048 dim) y, de forma opcional, `nvidia/llama-nemotron-rerank-1b-v2`, ambos con API compatible con OpenAI | `docker-compose.mac.yml` |
| **Ollama** | Sirve el LLM del agente (`qwen3:8b`, con *tool calling*), el VLM de la ingesta (`qwen2.5vl:7b`) y el LLM juez de la evaluación (`qwen2.5:7b`) | `agent.py`, `ingest.py`, `scripts/eval.py` |
| **Pydantic AI** | El agente: herramienta `buscar_en_paper`, salida tipada `AgentAnswer`, validación con `ModelRetry`, historial, límites de uso y *streaming* con `agent.iter()` | `backend/app/agent.py` |
| **OpenSearch** | Índice k-NN (HNSW, `cosinesimil`, 2048 dim) + BM25; búsqueda híbrida con fusión RRF | `ingest.py`, `retrieval.py` |
| **Redis** | Caché de respuestas, caché de embeddings de consultas e historial por sesión, con contadores de aciertos | `backend/app/cache.py` |
| **PostgreSQL** | Esquema normalizado: documentos, conversaciones, mensajes, ejecuciones del agente, búsquedas y fuentes | `backend/app/db.py` |
| **React** | Chat con *streaming*, estados de carga y error, fuentes, citas e historial persistente; `/admin` con KPIs, filtros y gráficas | `frontend/src` |
| **Docker** | Todo el sistema se levanta con un solo `docker compose up` (healthchecks, volúmenes persistentes, `.env`) | `docker-compose.mac.yml` |
| **ngrok** | Expone el frontend con una URL pública (perfil `public`) | servicio `ngrok` |

### Flujo de una pregunta
1. React manda `POST /api/chat/stream` con la pregunta y el `session_id`, y el backend responde con **Server-Sent Events**.
2. Si es el primer turno de la sesión y la pregunta ya está en **Redis**, se responde desde la caché (≈ milisegundos).
3. Si no, se carga el historial (Redis, o Postgres si Redis lo perdió) y corre el **agente de Pydantic AI**. El LLM decide la consulta, en inglés, y llama a `buscar_en_paper` una o varias veces (máximo 3).
4. La herramienta calcula el embedding con **vLLM** (cacheado en Redis), busca en **OpenSearch** por BM25 y kNN y fusiona los resultados con RRF (y el reranker, si está activado).
5. El LLM redacta la respuesta citando `[p. N]`, y los tokens se emiten a la UI conforme se generan. La función de salida construye un `AgentAnswer` tipado. Si el modelo respondió sin buscar o sin citar, `ModelRetry` lo obliga a corregir (la UI recibe un evento `reset`).
6. Se guardan en **PostgreSQL** los mensajes, los tokens, la latencia por etapa, las búsquedas y las fuentes.

## Hardware utilizado y justificación de modelos

**Equipo:** MacBook Air **M4**, **24 GB** de RAM unificada, 512 GB SSD, macOS. Sin GPU NVIDIA.
Docker corre en **Colima** (VM Linux ARM64) con **8 CPU y 14 GB**; Ollama corre nativo en macOS para usar la GPU (Metal).

| Rol | Modelo | Servidor | ¿Por qué? |
|---|---|---|---|
| LLM del agente | `qwen3:8b` (Q4, ~5 GB) | Ollama nativo (Metal) | El sugerido `nemotron-3-nano` solo existe en 30B-A3B (~24 GB en Q4): no cabe junto al resto en 24 GB. `qwen3:8b` hace *tool calling* fiable y, con el modo *thinking* desactivado (`LLM_REASONING_EFFORT=none`), genera ~15–20 tok/s en el M4. |
| Embeddings | `nvidia/Nemotron-3-Embed-1B-BF16` (2048 dim) | **vLLM** (imagen oficial CPU ARM64) | Es el modelo sugerido. Es multilingüe, así que funciona con preguntas en español sobre un paper en inglés (ver la evaluación). Con 1B de parámetros corre en CPU en ~100–200 ms por consulta. Usa los prefijos `query: ` / `passage: ` de su model card. |
| Reranker (opcional) | `nvidia/llama-nemotron-rerank-1b-v2` | **vLLM** (CPU ARM64) | Funciona (perfil `rerank`, con la plantilla `vllm/nemotron-rerank.jinja` que exige su model card), pero en este paper **no mejora** la recuperación y añade ~8 s en CPU, así que está desactivado por defecto (ver la evaluación). |
| VLM (figuras) | `qwen2.5vl:7b` (Qwen2.5-VL-7B-Instruct) | Ollama nativo | En la ingesta describe cada figura (tipo, componentes, texto visible) para que pueda recuperarse. vLLM en CPU sería demasiado lento para un VLM de 7B; en Ollama usa la GPU. |
| LLM juez | `qwen2.5:7b` | Ollama nativo | Es una familia o versión distinta a la del modelo que responde, para reducir el sesgo de autoevaluación. |

**¿Por qué cada servidor?** vLLM no tiene backend Metal: en Mac solo corre en CPU, lo cual sirve para modelos de *pooling* de 1B (embeddings y rerank), pero no para generar texto con un LLM de 8B. Ollama usa la GPU del M4 y es donde corren los modelos generativos (LLM, VLM y juez). En un servidor con GPU NVIDIA se usa `docker-compose.yml`, donde vLLM sirve además Qwen2.5-VL y Ollama sirve `nemotron-3-nano`.

**Memoria en uso aproximada:** OpenSearch 1.3 GB · vLLM-embed 5 GB · (vLLM-rerank 5 GB) · Postgres, Redis y backend < 0.5 GB · Ollama qwen3:8b ≈ 6 GB.

## Puesta en marcha (Mac Apple Silicon)

```bash
# 0) Una sola vez: herramientas y modelos de Ollama
brew install colima docker docker-compose ollama ngrok/ngrok/ngrok
mkdir -p ~/.docker && echo '{"cliPluginsExtraDirs":["/opt/homebrew/lib/docker/cli-plugins"]}' > ~/.docker/config.json  # si no tienes config previa
colima start --cpu 8 --memory 14 --disk 60
ollama serve &                     # o: brew services start ollama
ollama pull qwen3:8b && ollama pull qwen2.5vl:7b && ollama pull qwen2.5:7b

# 1) Configuración
cp .env.mac.example .env           # cambia ADMIN_TOKEN y pon NGROK_AUTHTOKEN

# 2) TODO el sistema con un solo comando (COMPOSE_FILE ya apunta a docker-compose.mac.yml)
docker compose up -d --build
#   1.ª vez: descarga imágenes y modelos de HF e ingiere el paper (~10 min).
#   Siguientes veces: la ingesta detecta que el índice ya tiene datos y termina sola.

#   UI:     http://localhost:8080
#   Admin:  http://localhost:8080/admin   (pide ADMIN_TOKEN)
#   API:    http://localhost:8000/docs

# 3) URL pública
docker compose --profile public up -d ngrok
curl -s localhost:4040/api/tunnels | python3 -c "import sys,json;print(json.load(sys.stdin)['tunnels'][0]['public_url'])"
```

### Volver a levantar la app (después de reiniciar la Mac / antes de la demo)

Los modelos, el índice y la base de datos persisten en volúmenes, así que basta con:

```bash
colima start --cpu 8 --memory 14       # VM de Docker
ollama serve &                         # LLM con GPU Metal (o: brew services start ollama)
docker compose up -d                   # todo el stack (la ingesta se omite si ya hay datos)
docker compose --profile public up -d ngrok
docker compose logs ngrok | grep url=  # URL pública (en el plan gratis puede cambiar) · o http://localhost:4040
```

Verifica con `curl -s localhost:8000/api/health`: todos los servicios deben salir en `"ok"`. Para apagar todo: `docker compose --profile public down && colima stop`.

Extras:
- **Reranker:** `docker compose --profile rerank up -d vllm-rerank`, `RERANK_ENABLED=true` en `.env` y `docker compose up -d backend`.
- **OpenSearch Dashboards:** `docker compose --profile tools up -d opensearch-dashboards` → http://localhost:5601
- **Cambiar de paper:** copia el PDF a `data/papers/` y corre `docker compose run --rm ingest python -m app.ingest /data/papers --recreate`. Acepta varios PDFs (soporte multi-artículo).
- **Lo que entendió Docling:** `data/processed/` guarda el Markdown completo, los chunks en JSON y las figuras en PNG.
- **Front con hot-reload:** `cd frontend && npm install && npm run dev` (hace proxy de `/api` a `localhost:8000`).
- **Servidor con GPU NVIDIA:** `cp .env.example .env` (sin `COMPOSE_FILE`) y usa `docker-compose.yml`.

## Evaluación

Todo se reproduce dentro del contenedor `backend`, y los resultados quedan en `eval/`:

```bash
docker compose exec backend python -m scripts.eval_retrieval   # recuperación: BM25 vs kNN vs híbrida vs +rerank
docker compose exec backend python -m scripts.eval             # respuestas end-to-end + LLM como juez
docker compose exec backend python -m scripts.bench_cache      # efecto de Redis en la latencia
```

El set de prueba es `eval/questions.json`: **23 preguntas** (20 respondibles sobre texto, tablas y figuras, y 3 fuera del alcance del artículo). Cada una tiene las páginas esperadas, palabras clave, una respuesta de referencia y su consulta en inglés.

### 1. Recuperación: ¿la búsqueda híbrida ayuda? → [`eval/retrieval_results.md`](eval/retrieval_results.md)

Mide si un fragmento del top-6 cae en la página correcta, con las 20 preguntas respondibles. **es** = la pregunta tal cual en español; **en** = la consulta en inglés como la genera el agente.

| Consulta | Configuración | Hit@1 | Hit@3 | Hit@6 | MRR | Latencia (ms) |
|---|---|---|---|---|---|---|
| es | BM25 (léxica) | 0.10 | 0.40 | 0.45 | **0.229** | 7 |
| es | kNN (vectorial) | 0.80 | 0.95 | 0.95 | **0.867** | 11 |
| es | Híbrida RRF | 0.25 | 0.70 | 0.90 | **0.491** | 15 |
| es | Híbrida RRF + rerank | 0.70 | 0.95 | 0.95 | **0.817** | 8,835 |
| en | BM25 (léxica) | 0.90 | 0.95 | 0.95 | **0.917** | 6 |
| en | kNN (vectorial) | 0.85 | 0.95 | 0.95 | **0.900** | 108 |
| en | Híbrida RRF | 0.90 | 0.95 | 0.95 | **0.925** | 13 |
| en | Híbrida RRF + rerank | 0.75 | 0.90 | 0.95 | **0.829** | 8,056 |

**Lectura:**
- Con las consultas que realmente usa el agente (**en**), la **híbrida es la mejor** (MRR 0.925 frente a 0.917 de BM25 y 0.900 de kNN), así que es la configuración por defecto (`RETRIEVAL_MODE=hybrid`).
- Con preguntas en español, BM25 casi no sirve (el paper está en inglés) y kNN, que es multilingüe, sostiene la recuperación. Por eso las instrucciones del agente le piden buscar en inglés.
- El **reranker** solo rescata el caso en español (MRR 0.49 → 0.82). En inglés no mejora y cuesta ~8 s por búsqueda en CPU, así que queda como perfil opcional.
- **Parámetros:** `TOP_K=6` (el Hit@6 ya se satura en 0.95), `CANDIDATES_K=20` por rama antes de la fusión RRF (k=60) y chunks de ≤512 tokens del `HybridChunker`, que caben en el contexto de 2048 del embedding y respetan las secciones.

### 2. Respuestas end-to-end + LLM como juez → [`eval/results.md`](eval/results.md)

| Métrica | Valor |
|---|---|
| Preguntas (respondibles / fuera de alcance) | 23 (20 / 3) · errores: 0 |
| Página correcta entre las fuentes | 0.95 |
| La respuesta cita una página correcta `[p. N]` | 0.90 |
| *Keyword recall* | 0.93 |
| Detecta si se puede o no responder con el paper | **1.00** (las 3 fuera de alcance se rechazan sin inventar) |
| Faithfulness (juez, 1–5) | **4.74** |
| Answer relevance (juez, 1–5) | **5.00** |
| Correctness vs. referencia (juez, 1–5, respondibles) | **4.55** |
| Latencia media / primer token (streaming) | 29.4 s / 19.8 s |
| Tokens promedio entrada / salida | 3,000 / 145 |

**Fallos observados:** en q02 (siglas NPFC) el agente buscó solo "NPFC" y no recuperó la definición, y en q14 omitió una de las siete emociones. Ambos casos están documentados en `eval/results.md` con el comentario del juez.

### 3. Efecto de Redis → [`eval/cache_results.md`](eval/cache_results.md)

| Caché | Sin Redis | Con Redis |
|---|---|---|
| Respuesta completa (misma pregunta, sesión nueva) | 20,585 ms | **7 ms** |
| Embedding de la consulta (vLLM en CPU) | 94.3 ms | **0.7 ms** |

Redis también guarda el historial por sesión (si se pierde, se reconstruye desde Postgres), y `/admin` muestra en vivo su tasa de aciertos y la latencia con y sin caché.


## Esquema de PostgreSQL

```mermaid
erDiagram
    conversations ||--o{ messages : tiene
    conversations ||--o{ agent_runs : tiene
    messages ||--|| agent_runs : "pregunta (user_message_id)"
    messages |o--o| agent_runs : "respuesta (assistant_message_id)"
    agent_runs ||--o{ run_searches : "llamadas a buscar_en_paper"
    agent_runs ||--o{ run_sources : "fragmentos dados al LLM"
    documents {
      int id PK
      text filename UK
      int pages
      int chunks
      int figures
      int tables
    }
    conversations {
      text id PK "session_id"
      text title
      timestamptz created_at
      timestamptz updated_at
    }
    messages {
      bigint id PK
      text conversation_id FK
      text role "user | assistant"
      text content
    }
    agent_runs {
      bigint id PK
      text model
      bool answerable
      int_array cited_pages
      int input_tokens
      int output_tokens
      int latency_ms
      int ttft_ms
      int embed_ms
      int search_ms
      int rerank_ms
      int llm_ms
      bool cache_hit
      text error
      smallint feedback
    }
    run_searches {
      bigint run_id PK
      int seq PK
      text query
      bool embed_cache_hit
    }
    run_sources {
      bigint run_id PK
      int rank PK
      text chunk_id
      int page
      text chunk_type
      real score
    }
```

La vista `v_interactions` une cada ejecución con su pregunta y su respuesta; es la que consulta `/admin`.

## Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/api/chat/stream` | SSE: `meta`, `search`, `sources`, `token`, `reset`, `done` o `error` |
| POST | `/api/chat` | `{question, session_id?}` → respuesta, `answerable`, `cited_pages`, fuentes, tokens y latencias por etapa |
| GET | `/api/conversations/{id}/messages` | historial de una conversación (la UI lo usa al recargar) |
| POST | `/api/interactions/{id}/feedback` | `{value: 1 \| -1}` |
| GET | `/api/health` | estado de Redis, Postgres, OpenSearch, Ollama y vLLM |
| GET | `/api/admin/stats?days&model` | KPIs, latencia por etapa, uso por modelo, serie diaria y páginas más usadas *(header `X-Admin-Token`)* |
| GET | `/api/admin/interactions?limit&offset&q&days&model&cache_hit&errors&answerable` | historial filtrable |
| GET | `/api/admin/documents` | papers indexados |
| POST | `/api/admin/search` | prueba la recuperación sin LLM (`mode`: bm25, knn o hybrid; `rerank`) |
| POST | `/api/admin/cache/clear` | vacía la caché de respuestas |

## Solución de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| `ollama: error` en `/api/health` | Ollama no corre en macOS | `ollama serve` (o `brew services start ollama`) y `ollama list` |
| `vllm_embed` no está *healthy* | primera descarga del modelo (~2.5 GB) | espera; revisa `docker compose logs -f vllm-embed` |
| vLLM: `Available RAM` muy baja o *engine core failed* | la VM de Colima tiene poca memoria | `colima stop && colima start --cpu 8 --memory 14` |
| `docker: unknown command: compose` | el plugin de Homebrew no está registrado | añade `cliPluginsExtraDirs` a `~/.docker/config.json` (ver arriba) |
| Respuestas lentas | el LLM corre en el M4 (~20–30 s por respuesta) | el *streaming* muestra texto desde el primer token; no actives el rerank |
| ngrok muestra una advertencia | plan gratuito | normal; el front ya manda `ngrok-skip-browser-warning` |
| **Seguridad** | | cambia `ADMIN_TOKEN` antes de exponer con ngrok; `.env` está en `.gitignore` |

## Estructura

```
academic-agent/
├── docker-compose.mac.yml   # Apple Silicon (vLLM CPU ARM64 + Ollama nativo)
├── docker-compose.yml       # servidor con GPU NVIDIA
├── .env.mac.example / .env.example
├── vllm/nemotron-rerank.jinja
├── backend/
│   ├── app/
│   │   ├── main.py          # FastAPI: chat (SSE), admin, health
│   │   ├── agent.py         # Pydantic AI: tool, salida tipada, streaming
│   │   ├── retrieval.py     # OpenSearch BM25 / kNN / híbrida RRF + rerank
│   │   ├── cache.py         # Redis
│   │   ├── db.py            # PostgreSQL (esquema normalizado)
│   │   ├── ingest.py        # Docling + Qwen2.5-VL + embeddings
│   │   └── config.py / schemas.py
│   └── scripts/             # eval.py · eval_retrieval.py · bench_cache.py
├── frontend/                # React + Vite, servido con nginx
├── eval/                    # questions.json + resultados (*.md, *.csv, *.json)
└── data/papers/             # el PDF
```
